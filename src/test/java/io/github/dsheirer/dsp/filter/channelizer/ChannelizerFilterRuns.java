/*
 * *****************************************************************************
 * Copyright (C) 2014-2026 Dennis Sheirer
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU General Public License as published by
 * the Free Software Foundation, either version 3 of the License, or
 * (at your option) any later version.
 *
 * This program is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU General Public License for more details.
 *
 * You should have received a copy of the GNU General Public License
 * along with this program.  If not, see <http://www.gnu.org/licenses/>
 * ****************************************************************************
 */

package io.github.dsheirer.dsp.filter.channelizer;

import io.github.dsheirer.sample.complex.InterleavedComplexSamples;
import java.lang.management.ManagementFactory;
import java.util.ArrayList;
import java.util.List;
import java.util.Random;
import java.util.concurrent.Callable;
import java.util.concurrent.CopyOnWriteArrayList;

/**
 * Runs whole channelizers with a chosen filter, for PolyphaseFilterTest and PolyphaseFilterBenchmark.  Nothing here
 * starts a tuner or touches settings: the channelizers only read the in-memory preferences that the tests and the
 * benchmark select.
 */
public final class ChannelizerFilterRuns
{
    /**
     * Requested taps per channel, as in PolyphaseChannelManager.POLYPHASE_CHANNELIZER_TAPS_PER_CHANNEL.
     */
    public static final int TAPS_PER_CHANNEL = PolyphaseFilterKernel.REQUESTED_TAPS_PER_CHANNEL;

    private ChannelizerFilterRuns()
    {
    }

    /**
     * Creates an object with the channelizer filter system property set to the selection during construction, then
     * restores the property.
     * @param selection for the property, or null for the default (property not set)
     */
    public static synchronized <T> T withSelection(String selection, Callable<T> constructor) throws Exception
    {
        String previous = System.getProperty(PolyphaseFilterFactory.SELECTION_PROPERTY);

        try
        {
            if(selection == null)
            {
                System.clearProperty(PolyphaseFilterFactory.SELECTION_PROPERTY);
            }
            else
            {
                System.setProperty(PolyphaseFilterFactory.SELECTION_PROPERTY, selection);
            }

            return constructor.call();
        }
        finally
        {
            if(previous == null)
            {
                System.clearProperty(PolyphaseFilterFactory.SELECTION_PROPERTY);
            }
            else
            {
                System.setProperty(PolyphaseFilterFactory.SELECTION_PROPERTY, previous);
            }
        }
    }

    /**
     * Random input samples.
     */
    public static float[] getSamples(int length, long seed)
    {
        float[] samples = new float[length];
        Random random = new Random(seed);

        for(int x = 0; x < samples.length; x++)
        {
            samples[x] = random.nextFloat() * 2f - 1f;
        }

        return samples;
    }

    /**
     * Splits the samples into buffers of varying length, so that blocks are split across buffers: about half the
     * buffers are shorter than a block, the others up to 4096 complex samples.
     * @param samplesPerBlock of the channelizer (floats)
     */
    public static List<InterleavedComplexSamples> getBuffers(float[] samples, int samplesPerBlock, long seed)
    {
        List<InterleavedComplexSamples> buffers = new ArrayList<>();
        Random random = new Random(seed);
        int pointer = 0;

        while(pointer < samples.length)
        {
            int complex = random.nextBoolean() ? 1 + random.nextInt(Math.max(1, samplesPerBlock / 2)) :
                1 + random.nextInt(4096);
            int length = Math.min(2 * complex, samples.length - pointer);
            float[] buffer = new float[length];
            System.arraycopy(samples, pointer, buffer, 0, length);
            buffers.add(new InterleavedComplexSamples(buffer, 0));
            pointer += length;
        }

        return buffers;
    }

    /**
     * Runs a started channelizer (filter, block reordering and IFFT) with the selected filter and collects the output
     * batches.
     * @param sampleRate of the input
     * @param selection of the filter (java, vector), or null for the default
     * @param samples input, a whole number of 1024-block batches
     * @param batches number of output batches expected
     */
    public static List<float[]> run(double sampleRate, String selection, float[] samples, int batches, long seed)
        throws Exception
    {
        List<float[]> collected = new CopyOnWriteArrayList<>();
        ComplexPolyphaseChannelizerM2 channelizer = withSelection(selection, () ->
            new ComplexPolyphaseChannelizerM2(sampleRate, TAPS_PER_CHANNEL)
            {
                @Override
                protected void dispatch(ChannelResultsBatch channelResults)
                {
                    collected.add(channelResults.getSamples().clone());
                }
            });

        channelizer.start();

        try
        {
            for(InterleavedComplexSamples buffer : getBuffers(samples, channelizer.getChannelCount(), seed))
            {
                channelizer.receive(buffer);
            }

            long timeout = System.currentTimeMillis() + 10_000;

            while(collected.size() < batches && System.currentTimeMillis() < timeout)
            {
                Thread.sleep(5);
            }
        }
        finally
        {
            channelizer.stop();
        }

        return new ArrayList<>(collected);
    }

    /**
     * Creates a channelizer that isn't started, for timing and allocation measurements of receive() alone: its filled
     * batches are returned to its batch pool instead of going to the IFFT thread.
     */
    public static ComplexPolyphaseChannelizerM2 createUnstarted(double sampleRate, String selection) throws Exception
    {
        return withSelection(selection, () -> new ComplexPolyphaseChannelizerM2(sampleRate, TAPS_PER_CHANNEL));
    }

    /**
     * Indicates if this JVM measures the bytes that each thread allocates.
     */
    public static boolean isAllocationMeasured()
    {
        return ManagementFactory.getThreadMXBean() instanceof com.sun.management.ThreadMXBean bean &&
            bean.isThreadAllocatedMemorySupported() && bean.isThreadAllocatedMemoryEnabled();
    }

    /**
     * Bytes allocated so far by the current thread.
     */
    public static long getAllocatedBytes()
    {
        return ((com.sun.management.ThreadMXBean)ManagementFactory.getThreadMXBean()).getCurrentThreadAllocatedBytes();
    }

    /**
     * Measures the bytes that the current thread allocates per block, after warm-up.
     * @param round runs some blocks on the current thread and returns how many
     * @param warmupNanos to run rounds before measuring, so that the JIT compiler has compiled the code
     * @param rounds to measure
     * @return bytes per block of each measured round
     */
    public static double[] measureAllocatedBytesPerBlock(Round round, long warmupNanos, int rounds)
    {
        long warmupEnd = System.nanoTime() + warmupNanos;

        while(System.nanoTime() < warmupEnd)
        {
            round.run();
        }

        double[] bytesPerBlock = new double[rounds];

        for(int x = 0; x < rounds; x++)
        {
            long before = getAllocatedBytes();
            long blocks = round.run();
            long after = getAllocatedBytes();
            bytesPerBlock[x] = (after - before) / (double)blocks;
        }

        return bytesPerBlock;
    }

    /**
     * Work measured in blocks.
     */
    @FunctionalInterface
    public interface Round
    {
        /**
         * Runs some blocks.
         * @return number of blocks
         */
        long run();
    }

    /**
     * Round that passes the buffers to the channelizer.
     * @return round, reporting the number of channelizer blocks
     */
    public static Round receiveRound(ComplexPolyphaseChannelizerM2 channelizer, List<InterleavedComplexSamples> buffers)
    {
        long floats = 0;

        for(InterleavedComplexSamples buffer : buffers)
        {
            floats += buffer.samples().length;
        }

        //Every block is channel count floats (half as many complex samples)
        final long blocks = floats / channelizer.getChannelCount();
        final InterleavedComplexSamples[] array = buffers.toArray(new InterleavedComplexSamples[0]);

        return () -> {
            for(InterleavedComplexSamples buffer : array)
            {
                channelizer.receive(buffer);
            }

            return blocks;
        };
    }
}
