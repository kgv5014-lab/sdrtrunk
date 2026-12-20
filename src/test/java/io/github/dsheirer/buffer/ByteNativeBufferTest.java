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
package io.github.dsheirer.buffer;

import io.github.dsheirer.sample.complex.ComplexSamples;
import io.github.dsheirer.sample.complex.InterleavedComplexSamples;
import java.nio.ByteBuffer;
import java.util.ArrayList;
import java.util.IdentityHashMap;
import java.util.Iterator;
import java.util.List;
import java.util.Map;
import java.util.Random;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.zip.CRC32;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotSame;
import static org.junit.jupiter.api.Assertions.assertSame;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * Tests for the RTL-SDR (unsigned 8-bit) native buffer (task T25): the converted samples are bit-identical to the
 * conversion before T25, the interleaved iterator reuses one array per thread, threads never share it, and the
 * conversion of a USB block no longer allocates new sample arrays.
 */
public class ByteNativeBufferTest
{
    /**
     * Bytes per RTL-SDR USB transfer (RTL2832TunerController.USB_TRANSFER_BUFFER_SIZE).
     */
    private static final int BLOCK_BYTES = 65_536;
    private static final int FRAGMENT_SIZE = 8192;
    private static final float SAMPLES_PER_MILLISECOND = 2400.0f;

    /**
     * CRC32 of the raw float bits that the interleaved iterator produced for goldenBuffers() on master before T25
     * (commit 8906d339), recorded by running this test on the unchanged code.
     */
    private static final long GOLDEN_INTERLEAVED_CRC = 1419377309L;

    /**
     * CRC32 of the raw float bits that the de-interleaved iterator produced for goldenBuffers() on master before T25.
     */
    private static final long GOLDEN_DEINTERLEAVED_CRC = 3419014190L;

    /**
     * CRC32 of the fragment timestamps for goldenBuffers() on master before T25.
     */
    private static final long GOLDEN_TIMESTAMPS_CRC = 3681919546L;

    /**
     * Invented test samples: random bytes with a fixed seed.
     */
    private static byte[] randomBytes(long seed, int length)
    {
        byte[] bytes = new byte[length];
        new Random(seed).nextBytes(bytes);
        return bytes;
    }

    /**
     * The interleaved conversion exactly as master did it before T25: a new array for every fragment.
     */
    static List<InterleavedComplexSamples> referenceInterleaved(byte[] samples, long timestamp, float averageDc,
                                                                float samplesPerMillisecond)
    {
        List<InterleavedComplexSamples> fragments = new ArrayList<>();

        for(int pointer = 0; pointer < samples.length; pointer += FRAGMENT_SIZE * 2)
        {
            long fragmentTimestamp = timestamp + (long)(pointer / 2 / samplesPerMillisecond);
            float[] converted = new float[FRAGMENT_SIZE * 2];

            for(int x = 0; x < converted.length; x++)
            {
                converted[x] = (((float)(0xFF & samples[pointer + x]) - 127.5f) / 128.0f) - averageDc;
            }

            fragments.add(new InterleavedComplexSamples(converted, fragmentTimestamp));
        }

        return fragments;
    }

    private static void assertBitIdentical(float[] expected, float[] actual, String label)
    {
        assertEquals(expected.length, actual.length, label + " length");

        for(int x = 0; x < expected.length; x++)
        {
            if(Float.floatToRawIntBits(expected[x]) != Float.floatToRawIntBits(actual[x]))
            {
                throw new AssertionError(label + " differs at index " + x + ": expected " + expected[x] + " actual " +
                    actual[x]);
            }
        }
    }

    private static void update(CRC32 crc, float[] values)
    {
        ByteBuffer bytes = ByteBuffer.allocate(values.length * 4);

        for(float value : values)
        {
            bytes.putInt(Float.floatToRawIntBits(value));
        }

        crc.update(bytes.array());
    }

    /**
     * Golden input: three USB blocks with different DC corrections, including zero.
     */
    private static List<ByteNativeBuffer> goldenBuffers()
    {
        float[] dcs = {0.0f, 0.0123f, -0.03125f};
        List<ByteNativeBuffer> buffers = new ArrayList<>();

        for(int x = 0; x < dcs.length; x++)
        {
            buffers.add(new ByteNativeBuffer(randomBytes(0x725L + x, BLOCK_BYTES), 1_000_000L + x * 14,
                dcs[x], SAMPLES_PER_MILLISECOND));
        }

        return buffers;
    }

    /**
     * Test: the interleaved and de-interleaved samples are bit-for-bit what master produced before T25 (golden CRCs
     * recorded on the unchanged code), with the fragment timestamps unchanged.
     */
    @Test
    void conversionMatchesMasterGolden()
    {
        CRC32 interleaved = new CRC32();
        CRC32 deinterleaved = new CRC32();
        CRC32 timestamps = new CRC32();

        for(ByteNativeBuffer buffer : goldenBuffers())
        {
            Iterator<InterleavedComplexSamples> iterator = buffer.iteratorInterleaved();

            while(iterator.hasNext())
            {
                InterleavedComplexSamples samples = iterator.next();
                update(interleaved, samples.samples());
                timestamps.update(ByteBuffer.allocate(8).putLong(samples.timestamp()).array());
            }

            Iterator<ComplexSamples> complexIterator = buffer.iterator();

            while(complexIterator.hasNext())
            {
                ComplexSamples samples = complexIterator.next();
                update(deinterleaved, samples.i());
                update(deinterleaved, samples.q());
            }
        }

        System.out.println("T25 golden: interleaved CRC " + interleaved.getValue() + " de-interleaved CRC " +
            deinterleaved.getValue() + " timestamps CRC " + timestamps.getValue());
        assertEquals(GOLDEN_INTERLEAVED_CRC, interleaved.getValue(), "Interleaved samples changed");
        assertEquals(GOLDEN_DEINTERLEAVED_CRC, deinterleaved.getValue(), "De-interleaved samples changed");
        assertEquals(GOLDEN_TIMESTAMPS_CRC, timestamps.getValue(), "Fragment timestamps changed");
    }

    /**
     * Test: every interleaved fragment equals the pre-T25 conversion bit-for-bit, for many random blocks and DC values,
     * including the timestamps.
     */
    @Test
    void interleavedMatchesFreshArrayConversion()
    {
        Random random = new Random(25L);

        for(int trial = 0; trial < 50; trial++)
        {
            byte[] bytes = randomBytes(random.nextLong(), BLOCK_BYTES * (1 + trial % 2));
            float dc = (random.nextFloat() - 0.5f) * 0.1f;
            long timestamp = 1_700_000_000_000L + trial * 27;
            List<InterleavedComplexSamples> expected = referenceInterleaved(bytes, timestamp, dc,
                SAMPLES_PER_MILLISECOND);
            Iterator<InterleavedComplexSamples> iterator = new ByteNativeBuffer(bytes, timestamp, dc,
                SAMPLES_PER_MILLISECOND).iteratorInterleaved();

            for(int x = 0; x < expected.size(); x++)
            {
                assertTrue(iterator.hasNext(), "Fragment " + x);
                InterleavedComplexSamples actual = iterator.next();
                assertBitIdentical(expected.get(x).samples(), actual.samples(), "Trial " + trial + " fragment " + x);
                assertEquals(expected.get(x).timestamp(), actual.timestamp(), "Trial " + trial + " timestamp " + x);
            }

            assertFalse(iterator.hasNext());
        }
    }

    /**
     * Test: on one thread the interleaved iterator hands out the same array for every fragment of every buffer, so
     * no new sample arrays are made per block, while the de-interleaved iterator still makes new arrays (its
     * fragments are kept by SharedNativeBuffer).
     */
    @Test
    void interleavedReusesOneArrayPerThread()
    {
        float[] first = null;

        for(ByteNativeBuffer buffer : goldenBuffers())
        {
            Iterator<InterleavedComplexSamples> iterator = buffer.iteratorInterleaved();

            while(iterator.hasNext())
            {
                float[] samples = iterator.next().samples();

                if(first == null)
                {
                    first = samples;
                }

                assertSame(first, samples);
            }
        }

        Iterator<ComplexSamples> iterator = goldenBuffers().getFirst().iterator();
        ComplexSamples a = iterator.next();
        ComplexSamples b = iterator.next();
        assertNotSame(a.i(), b.i());
        assertNotSame(a.q(), b.q());
        assertNotSame(first, a.i());
    }

    /**
     * Test: threads never share a conversion array.  Several threads iterate the same buffers at the same time, as the
     * channelizer, spectrum, recorder and noise floor threads do with one tuner buffer; every fragment each thread
     * reads equals the pre-T25 conversion bit-for-bit while it reads it, and each thread has its own array.
     */
    @Test
    void concurrentThreadsReadOnlyTheirOwnFragments() throws Exception
    {
        List<ByteNativeBuffer> buffers = new ArrayList<>();
        List<List<InterleavedComplexSamples>> expected = new ArrayList<>();
        Random random = new Random(0x2525L);

        for(int x = 0; x < 6; x++)
        {
            byte[] bytes = randomBytes(random.nextLong(), BLOCK_BYTES);
            float dc = (random.nextFloat() - 0.5f) * 0.05f;
            buffers.add(new ByteNativeBuffer(bytes, 5_000L + x, dc, SAMPLES_PER_MILLISECOND));
            expected.add(referenceInterleaved(bytes, 5_000L + x, dc, SAMPLES_PER_MILLISECOND));
        }

        int threads = 4;
        ExecutorService executor = Executors.newFixedThreadPool(threads);
        CountDownLatch start = new CountDownLatch(1);

        try
        {
            List<Future<float[]>> results = new ArrayList<>();

            for(int t = 0; t < threads; t++)
            {
                int offset = t;
                results.add(executor.submit(() -> {
                    start.await();
                    float[] array = null;

                    for(int round = 0; round < 150; round++)
                    {
                        int index = (round + offset) % buffers.size();
                        Iterator<InterleavedComplexSamples> iterator = buffers.get(index).iteratorInterleaved();
                        int fragment = 0;

                        while(iterator.hasNext())
                        {
                            float[] samples = iterator.next().samples();
                            //Yield so the other threads convert while this one reads its fragment
                            Thread.yield();
                            assertBitIdentical(expected.get(index).get(fragment).samples(), samples,
                                "Buffer " + index + " fragment " + fragment);
                            array = samples;
                            fragment++;
                        }
                    }

                    return array;
                }));
            }

            start.countDown();
            Map<float[], Boolean> arrays = new IdentityHashMap<>();

            for(Future<float[]> result : results)
            {
                arrays.put(result.get(), Boolean.TRUE);
            }

            assertEquals(threads, arrays.size(), "Each thread converts into its own array");
        }
        finally
        {
            executor.shutdownNow();
        }
    }
}
