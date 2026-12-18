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
import io.github.dsheirer.vector.calibrate.Implementation;
import java.util.List;
import java.util.Random;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.TimeUnit;
import jdk.incubator.vector.FloatVector;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertInstanceOf;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertSame;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.junit.jupiter.api.Assumptions.assumeTrue;

/**
 * Review finding F1 of task T16: uncompiled Vector API code is several times slower than real time, so a channelizer
 * must not run the vector filter until the JVM's background warm-up has compiled it.  Until then it runs the Java loop,
 * and the switch doesn't change the output.
 *
 * The tests run with the in-memory preferences that the Gradle test task selects, so they never read or change the
 * user's settings.  They start nothing but the warm-up's own background thread.
 */
public class PolyphaseFilterWarmUpTest
{
    private static final double[] SAMPLE_RATES = {50_000.0, 200_000.0, 1_920_000.0, 2_400_000.0, 3_200_000.0,
        10_000_000.0};

    /**
     * Time for the real warm-up.  It takes one to three seconds on an idle PC; the limit allows for a busy one.
     */
    private static final long WARM_UP_TIMEOUT_SECONDS = 120;

    @Test
    void channelizerFilterStartsOnTheJavaLoopUntilTheVectorFilterIsCompiled() throws Exception
    {
        float[] taps = new float[16 * 3];

        //Before the fix, the channelizer got the vector filter itself and ran it uncompiled from its first block
        PolyphaseFilter selected = ChannelizerFilterRuns.withSelection(PolyphaseFilterFactory.SELECTION_VECTOR,
            () -> PolyphaseFilterFactory.getChannelizerFilter(taps, 16, 3));
        assertInstanceOf(HandOffPolyphaseFilter.class, selected);

        if(PolyphaseFilterFactory.getDefault().implementation() == Implementation.VECTOR_SIMD_PREFERRED)
        {
            assertInstanceOf(HandOffPolyphaseFilter.class, ChannelizerFilterRuns.withSelection(null,
                () -> PolyphaseFilterFactory.getChannelizerFilter(taps, 16, 3)));
        }

        PolyphaseFilterWarmUp warmUp = new PolyphaseFilterWarmUp();
        HandOffPolyphaseFilter filter = new HandOffPolyphaseFilter(taps, 16, 3, warmUp, false);
        float[] samples = new float[16 * 3];
        float[] accumulator = new float[16];

        for(int block = 0; block < 100; block++)
        {
            filter.filter(samples, 0, accumulator);
            assertFalse(filter.isUsingVector(), "vector filter used before the warm-up finished, block " + block);
        }

        warmUp.finish(PolyphaseFilterWarmUp.Outcome.VECTOR_FASTER, "test");
        assertFalse(filter.isUsingVector(), "switches at the next block");
        filter.filter(samples, 0, accumulator);
        assertTrue(filter.isUsingVector(), "vector filter used after the warm-up");
    }

    @Test
    void handOffFollowsTheWarmUpOutcome()
    {
        float[] taps = new float[16 * 3];
        float[] samples = new float[16 * 3];
        float[] accumulator = new float[16];

        for(PolyphaseFilterWarmUp.Outcome outcome : PolyphaseFilterWarmUp.Outcome.values())
        {
            if(outcome == PolyphaseFilterWarmUp.Outcome.RUNNING)
            {
                continue;
            }

            for(boolean selected : new boolean[]{false, true})
            {
                PolyphaseFilterWarmUp warmUp = new PolyphaseFilterWarmUp();
                HandOffPolyphaseFilter filter = new HandOffPolyphaseFilter(taps, 16, 3, warmUp, selected);
                filter.filter(samples, 0, accumulator);
                warmUp.finish(outcome, "test");
                filter.filter(samples, 0, accumulator);

                boolean expected = switch(outcome)
                {
                    case VECTOR_FASTER -> true;
                    case VECTOR_NOT_FASTER -> selected;
                    default -> false;
                };

                assertEquals(expected, filter.isUsingVector(), outcome + ", selected with the property: " + selected);

                //The outcome is set once
                warmUp.finish(PolyphaseFilterWarmUp.Outcome.VECTOR_FASTER, "later");
                assertEquals(outcome, warmUp.getOutcome());
                filter.filter(samples, 0, accumulator);
                assertEquals(expected, filter.isUsingVector(), outcome + " stays decided");
            }
        }
    }

    @Test
    void switchToTheVectorFilterMidStreamIsBitIdentical()
    {
        Random random = new Random(0xF1L);

        for(double sampleRate : SAMPLE_RATES)
        {
            PolyphaseFilterKernel kernel = new PolyphaseFilterKernel(sampleRate);
            float[] input = kernel.getInput(207, 1, random);
            PolyphaseFilterWarmUp warmUp = new PolyphaseFilterWarmUp();
            PolyphaseFilterKernel.Driver java = kernel.newDriver(kernel.newFilter(Implementation.SCALAR), input);
            HandOffPolyphaseFilter handOff = new HandOffPolyphaseFilter(
                kernel.getAlignedFilter(), kernel.getSubChannelCount(), kernel.getTapsPerChannel(), warmUp, false);
            PolyphaseFilterKernel.Driver driver = kernel.newDriver(handOff, input);

            for(int block = 0; block < 200; block++)
            {
                if(block == 77)
                {
                    warmUp.finish(PolyphaseFilterWarmUp.Outcome.VECTOR_FASTER, "test");
                }

                PolyphaseFilterTest.assertBitIdentical(java.block().clone(), driver.block(), "kernel " +
                    kernel.getChannelCount() + " channels, block " + block);
                assertEquals(block >= 77, handOff.isUsingVector(), "block " + block);
            }
        }
    }

    @Test
    void channelizerSwitchingMidStreamIsBitIdenticalToTheJavaLoop() throws Exception
    {
        for(double sampleRate : SAMPLE_RATES)
        {
            int channelCount = ComplexPolyphaseChannelizerM2.getChannelCount(sampleRate);
            int batches = channelCount <= 8 ? 4 : 2;
            float[] samples = ChannelizerFilterRuns.getSamples(batches * 1024 * channelCount, 0xF1F1L);
            long seed = 99 + channelCount;
            List<float[]> java = ChannelizerFilterRuns.run(sampleRate, PolyphaseFilterFactory.SELECTION_JAVA, samples,
                batches, seed);

            //Same channelizer and buffers, with a hand-off filter whose warm-up finishes half way through
            PolyphaseFilterWarmUp warmUp = new PolyphaseFilterWarmUp();
            List<float[]> collected = new CopyOnWriteArrayList<>();
            ComplexPolyphaseChannelizerM2 channelizer = ChannelizerFilterRuns.withSelection(
                PolyphaseFilterFactory.SELECTION_JAVA, () -> new ComplexPolyphaseChannelizerM2(sampleRate,
                    ChannelizerFilterRuns.TAPS_PER_CHANNEL)
                {
                    @Override
                    protected void dispatch(ChannelResultsBatch channelResults)
                    {
                        collected.add(channelResults.getSamples().clone());
                    }
                });
            PolyphaseFilterKernel kernel = new PolyphaseFilterKernel(sampleRate);
            HandOffPolyphaseFilter handOff = new HandOffPolyphaseFilter(
                kernel.getAlignedFilter(), kernel.getSubChannelCount(), kernel.getTapsPerChannel(), warmUp, false);
            channelizer.setPolyphaseFilter(handOff);
            List<InterleavedComplexSamples> buffers = ChannelizerFilterRuns.getBuffers(samples,
                channelizer.getChannelCount(), seed);
            channelizer.start();

            try
            {
                for(int x = 0; x < buffers.size(); x++)
                {
                    if(x == buffers.size() / 2)
                    {
                        warmUp.finish(PolyphaseFilterWarmUp.Outcome.VECTOR_FASTER, "test");
                    }

                    channelizer.receive(buffers.get(x));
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

            assertTrue(handOff.isUsingVector(), channelCount + " channels: switched to the vector filter");
            assertEquals(batches, collected.size(), channelCount + " channels: batches");

            for(int batch = 0; batch < batches; batch++)
            {
                PolyphaseFilterTest.assertBitIdentical(java.get(batch), collected.get(batch), "channelizer " +
                    channelCount + " channels, switching vs java, batch " + batch);
            }
        }
    }

    @Test
    void warmUpThreadIsALowestPriorityDaemonStartedOncePerJvm()
    {
        Thread thread = PolyphaseFilterWarmUp.newThread(() -> {});
        assertTrue(thread.isDaemon(), "daemon: never keeps SDRTrunk from exiting");
        assertEquals(Thread.MIN_PRIORITY, thread.getPriority());
        assertEquals(PolyphaseFilterWarmUp.THREAD_NAME, thread.getName());
        assertSame(PolyphaseFilterWarmUp.getInstance(), PolyphaseFilterWarmUp.getInstance());
    }

    @Test
    void realWarmUpCompilesTheVectorFilterAndFindsItFaster() throws Exception
    {
        assumeTrue(FloatVector.SPECIES_PREFERRED.vectorBitSize() >= PolyphaseFilterFactory.MINIMUM_DEFAULT_VECTOR_BITS,
            "vector filter is not the default on this CPU");

        //The JVM's own warm-up, on its background thread
        PolyphaseFilterWarmUp warmUp = PolyphaseFilterWarmUp.getInstance();
        assertTrue(warmUp.await(WARM_UP_TIMEOUT_SECONDS, TimeUnit.SECONDS), "warm-up finished: " +
            warmUp.getSummary());
        System.out.println("Warm-up: " + warmUp.getOutcome() + ", " + warmUp.getSummary());
        assertNotEquals(PolyphaseFilterWarmUp.Outcome.FAILED, warmUp.getOutcome(), warmUp.getSummary());
        assertEquals(PolyphaseFilterWarmUp.Outcome.VECTOR_FASTER, warmUp.getOutcome(), warmUp.getSummary());

        //A channelizer created now switches to the vector filter at its first block
        ComplexPolyphaseChannelizerM2 channelizer = ChannelizerFilterRuns.createUnstarted(2_400_000.0, null);
        HandOffPolyphaseFilter filter = assertInstanceOf(HandOffPolyphaseFilter.class,
            channelizer.getPolyphaseFilter());
        float[] samples = ChannelizerFilterRuns.getSamples(4096, 3);
        channelizer.receive(new InterleavedComplexSamples(samples, 0));
        assertTrue(filter.isUsingVector());
    }

    @Test
    void warmUpGivesAnOutcomeOnTheCallingThread()
    {
        //A second, private warm-up run on this thread: it must end with an outcome and never leave RUNNING
        PolyphaseFilterWarmUp warmUp = new PolyphaseFilterWarmUp();
        assertEquals(PolyphaseFilterWarmUp.Outcome.RUNNING, warmUp.getOutcome());
        warmUp.run();
        assertNotEquals(PolyphaseFilterWarmUp.Outcome.RUNNING, warmUp.getOutcome());
        assertNotEquals(PolyphaseFilterWarmUp.Outcome.FAILED, warmUp.getOutcome(), warmUp.getSummary());
    }
}
