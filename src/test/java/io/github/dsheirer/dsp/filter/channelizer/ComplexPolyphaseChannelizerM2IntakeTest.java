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

import io.github.dsheirer.buffer.ByteNativeBuffer;
import io.github.dsheirer.buffer.ByteNativeBufferFactory;
import io.github.dsheirer.buffer.INativeBuffer;
import io.github.dsheirer.sample.complex.InterleavedComplexSamples;
import java.lang.management.ManagementFactory;
import java.nio.ByteBuffer;
import java.util.ArrayList;
import java.util.Iterator;
import java.util.List;
import java.util.Random;
import java.util.concurrent.CopyOnWriteArrayList;
import org.junit.jupiter.api.Assumptions;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * Task T25: the RTL-SDR path into the polyphase channelizer (USB block, ByteNativeBufferFactory, the native buffer's
 * interleaved iterator, ComplexPolyphaseChannelizerM2.receive) as PolyphaseChannelManager.NativeBufferReceiver runs
 * it.  The channelizer output must be bit-identical to the output from the conversion before T25, which made new
 * sample arrays for every fragment, and the bytes allocated per USB block are measured.
 */
public class ComplexPolyphaseChannelizerM2IntakeTest
{
    private static final double SAMPLE_RATE = 2_400_000.0;
    private static final int TAPS_PER_CHANNEL = 9; //PolyphaseChannelManager.POLYPHASE_CHANNELIZER_TAPS_PER_CHANNEL
    private static final int BLOCK_BYTES = 65_536; //RTL2832TunerController.USB_TRANSFER_BUFFER_SIZE
    private static final int FRAGMENT_SIZE = 8192;

    /**
     * Invented USB blocks: random bytes around the 127.5 midpoint with a small DC offset, fixed seed.
     */
    private static List<byte[]> blocks(int count)
    {
        Random random = new Random(0x7255L);
        List<byte[]> blocks = new ArrayList<>();

        for(int b = 0; b < count; b++)
        {
            byte[] block = new byte[BLOCK_BYTES];

            for(int x = 0; x < block.length; x++)
            {
                block[x] = (byte)Math.max(0, Math.min(255, (int)(130 + random.nextGaussian() * 30)));
            }

            blocks.add(block);
        }

        return blocks;
    }

    /**
     * Makes native buffers from the blocks the way RTL2832TunerController.receive() does: through one
     * ByteNativeBufferFactory, from a direct (native-like) byte buffer, so the DC correction runs too.
     */
    private static List<INativeBuffer> nativeBuffers(List<byte[]> blocks)
    {
        ByteNativeBufferFactory factory = new ByteNativeBufferFactory();
        factory.setSamplesPerMillisecond((float)(SAMPLE_RATE / 1000.0));
        List<INativeBuffer> buffers = new ArrayList<>();
        long timestamp = 1_700_000_000_000L;

        for(byte[] block : blocks)
        {
            ByteBuffer direct = ByteBuffer.allocateDirect(block.length);
            direct.put(block).flip();
            buffers.add(factory.getBuffer(direct, timestamp));
            timestamp += 14;
        }

        return buffers;
    }

    /**
     * The intake loop of PolyphaseChannelManager.NativeBufferReceiver.receive().
     */
    private static void intake(ComplexPolyphaseChannelizerM2 channelizer, INativeBuffer buffer)
    {
        Iterator<InterleavedComplexSamples> iterator = buffer.iteratorInterleaved();

        while(iterator.hasNext())
        {
            channelizer.receive(iterator.next());
        }
    }

    /**
     * The intake loop fed by the conversion exactly as master did it before T25: a new array for every fragment.
     */
    private static void intakeReference(ComplexPolyphaseChannelizerM2 channelizer, byte[] block, long timestamp,
                                        float averageDc)
    {
        float samplesPerMillisecond = (float)(SAMPLE_RATE / 1000.0);

        for(int pointer = 0; pointer < block.length; pointer += FRAGMENT_SIZE * 2)
        {
            long fragmentTimestamp = timestamp + (long)(pointer / 2 / samplesPerMillisecond);
            float[] converted = new float[FRAGMENT_SIZE * 2];

            for(int x = 0; x < converted.length; x++)
            {
                converted[x] = (((float)(0xFF & block[pointer + x]) - 127.5f) / 128.0f) - averageDc;
            }

            channelizer.receive(new InterleavedComplexSamples(converted, fragmentTimestamp));
        }
    }

    private static ComplexPolyphaseChannelizerM2 recordingChannelizer(List<float[]> batches,
                                                                      List<Long> timestamps) throws Exception
    {
        return new ComplexPolyphaseChannelizerM2(SAMPLE_RATE, TAPS_PER_CHANNEL)
        {
            @Override
            protected void dispatch(ChannelResultsBatch channelResults)
            {
                batches.add(channelResults.getSamples().clone());
                timestamps.add(channelResults.getTimestamp());
            }
        };
    }

    private static void await(List<float[]> batches, int count) throws InterruptedException
    {
        long timeout = System.currentTimeMillis() + 30_000;

        while(batches.size() < count && System.currentTimeMillis() < timeout)
        {
            Thread.sleep(5);
        }
    }

    /**
     * Test: the channelizer output (every sample of every batch, after the IFFT) and the batch timestamps are
     * bit-identical whether the channelizer is fed by the native buffer's interleaved iterator, as
     * PolyphaseChannelManager does, or by the conversion before T25 with a new array for every fragment.
     */
    @Test
    void channelizerOutputIsBitIdentical() throws Exception
    {
        List<byte[]> blocks = blocks(24);
        float samplesPerMillisecond = (float)(SAMPLE_RATE / 1000.0);

        List<float[]> expectedBatches = new CopyOnWriteArrayList<>();
        List<Long> expectedTimestamps = new CopyOnWriteArrayList<>();
        List<float[]> actualBatches = new CopyOnWriteArrayList<>();
        List<Long> actualTimestamps = new CopyOnWriteArrayList<>();
        ComplexPolyphaseChannelizerM2 expected = recordingChannelizer(expectedBatches, expectedTimestamps);
        ComplexPolyphaseChannelizerM2 actual = recordingChannelizer(actualBatches, actualTimestamps);

        //24 blocks of 32768 samples at 48 samples per channelizer block are 16384 blocks: 16 batches
        int batchCount = 16;
        expected.start();
        actual.start();

        try
        {
            long timestamp = 1_700_000_000_000L;

            for(int b = 0; b < blocks.size(); b++)
            {
                //A DC correction that drifts from block to block, as the factory's does
                float averageDc = 0.0234f - b * 0.0007f;
                intakeReference(expected, blocks.get(b), timestamp, averageDc);
                intake(actual, new ByteNativeBuffer(blocks.get(b), timestamp, averageDc, samplesPerMillisecond));
                timestamp += 14;
            }

            await(expectedBatches, batchCount);
            await(actualBatches, batchCount);
        }
        finally
        {
            expected.stop();
            actual.stop();
        }

        assertEquals(batchCount, expectedBatches.size(), "Expected batches");
        assertEquals(batchCount, actualBatches.size(), "Actual batches");
        assertEquals(expectedTimestamps, actualTimestamps, "Batch timestamps");

        for(int b = 0; b < batchCount; b++)
        {
            float[] e = expectedBatches.get(b);
            float[] a = actualBatches.get(b);
            assertEquals(e.length, a.length, "Batch " + b + " length");

            for(int x = 0; x < e.length; x++)
            {
                if(Float.floatToRawIntBits(e[x]) != Float.floatToRawIntBits(a[x]))
                {
                    throw new AssertionError("Batch " + b + " differs at " + x + ": " + e[x] + " vs " + a[x]);
                }
            }
        }
    }

    private static long allocatedBytes()
    {
        return ((com.sun.management.ThreadMXBean)ManagementFactory.getThreadMXBean()).getCurrentThreadAllocatedBytes();
    }

    /**
     * Measurement: bytes allocated per USB block on the polyphase buffer processor's path (the native buffer's
     * interleaved conversion and the channelizer intake), steady state after warm-up.  The channelizer is not
     * started, so each finished batch goes straight back to its pool, as it does when the IFFT thread keeps up.
     * The factory's copy of the USB block (on the USB thread) is measured separately.  Before T25 the conversion
     * allocated four new 64 KiB float arrays per block (262,144 bytes plus small objects).
     */
    @Test
    void allocationPerBlock() throws Exception
    {
        com.sun.management.ThreadMXBean bean = (com.sun.management.ThreadMXBean)ManagementFactory.getThreadMXBean();
        Assumptions.assumeTrue(bean.isThreadAllocatedMemorySupported() && bean.isThreadAllocatedMemoryEnabled(),
            "Thread allocation measurement is not available");

        List<byte[]> blocks = blocks(16);
        List<INativeBuffer> buffers = nativeBuffers(blocks);
        ComplexPolyphaseChannelizerM2 channelizer = new ComplexPolyphaseChannelizerM2(SAMPLE_RATE, TAPS_PER_CHANNEL);
        float[] sink = new float[FRAGMENT_SIZE * 2];
        int warmup = 3000;
        int measured = 3000;

        //Conversion alone: iterate and copy each fragment out, as the spectrum and the overlap-save intake do
        for(int x = 0; x < warmup; x++)
        {
            convert(buffers.get(x % buffers.size()), sink);
        }

        long start = allocatedBytes();

        for(int x = 0; x < measured; x++)
        {
            convert(buffers.get(x % buffers.size()), sink);
        }

        long conversion = (allocatedBytes() - start) / measured;

        //Conversion and the polyphase channelizer intake, as PolyphaseChannelManager runs them
        for(int x = 0; x < warmup; x++)
        {
            intake(channelizer, buffers.get(x % buffers.size()));
        }

        start = allocatedBytes();

        for(int x = 0; x < measured; x++)
        {
            intake(channelizer, buffers.get(x % buffers.size()));
        }

        long polyphaseIntake = (allocatedBytes() - start) / measured;

        //The factory's copy of the USB block out of native memory (RTL2832TunerController.receive on the USB thread)
        ByteNativeBufferFactory factory = new ByteNativeBufferFactory();
        factory.setSamplesPerMillisecond((float)(SAMPLE_RATE / 1000.0));
        ByteBuffer direct = ByteBuffer.allocateDirect(BLOCK_BYTES);
        direct.put(blocks.getFirst()).flip();
        long sum = 0;

        for(int x = 0; x < warmup; x++)
        {
            direct.rewind();
            sum += factory.getBuffer(direct, x).sampleCount();
        }

        start = allocatedBytes();

        for(int x = 0; x < measured; x++)
        {
            direct.rewind();
            sum += factory.getBuffer(direct, x).sampleCount();
        }

        long factoryCopy = (allocatedBytes() - start) / measured;

        System.out.println("T25 allocation per USB block (" + BLOCK_BYTES + " bytes): conversion " + conversion +
            " bytes, conversion + polyphase intake " + polyphaseIntake + " bytes, factory copy " + factoryCopy +
            " bytes (checksum " + sum + ", sink " + sink[0] + ")");

        //Before T25: 262,144 bytes of float arrays per block.  After: no new sample arrays (a few small objects)
        assertTrue(conversion < 4096, "Conversion allocated " + conversion + " bytes per block");
        assertTrue(polyphaseIntake < 16_384, "Polyphase intake allocated " + polyphaseIntake +
            " bytes per block");
    }

    private static void convert(INativeBuffer buffer, float[] sink)
    {
        Iterator<InterleavedComplexSamples> iterator = buffer.iteratorInterleaved();

        while(iterator.hasNext())
        {
            float[] samples = iterator.next().samples();
            System.arraycopy(samples, 0, sink, 0, samples.length);
        }
    }
}
