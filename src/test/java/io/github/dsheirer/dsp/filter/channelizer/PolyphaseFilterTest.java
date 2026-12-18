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
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Random;
import java.util.concurrent.TimeUnit;
import jdk.incubator.vector.FloatVector;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertInstanceOf;
import static org.junit.jupiter.api.Assertions.assertNotSame;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.junit.jupiter.api.Assumptions.assumeTrue;

/**
 * Channelizer filter (task T16): the Vector API filter, the channelizer's default on CPUs with vectors of at least 256
 * bits, gives bit-for-bit the same output as the channelizer's Java loop, for the filter alone and for the whole
 * channelizer (filter, block reordering and IFFT), does not allocate per block, and the Java loop can still be selected.
 *
 * The tests run with the in-memory preferences that the Gradle test task selects, so they never read or change the
 * user's settings.
 */
public class PolyphaseFilterTest
{
    /**
     * Sample rates whose channel counts cover the vector tail cases and the live and other tuner sizes: 2, 8, 72, 96,
     * 128 and 400 channels.
     */
    private static final double[] SAMPLE_RATES = {50_000.0, 200_000.0, 1_920_000.0, 2_400_000.0, 3_200_000.0,
        10_000_000.0};
    private static final int[] CHANNEL_COUNTS = {2, 8, 72, 96, 128, 400};

    /**
     * Blocks per kernel check.  The sample window wraps to the end of the buffer every 33 blocks.
     */
    private static final int KERNEL_BLOCKS = 200;

    /**
     * Largest allowed average allocation per block of the vector path after warm-up.  The vector filter itself
     * allocates nothing once compiled; the channelizer allocates one small batch object per 1024 blocks.  Without
     * escape analysis of the vector objects, each block would allocate several kilobytes.
     */
    private static final double MAXIMUM_BYTES_PER_BLOCK = 4.0;

    @Test
    void sampleRatesCoverTheChannelCounts()
    {
        for(int x = 0; x < SAMPLE_RATES.length; x++)
        {
            assertEquals(CHANNEL_COUNTS[x], ComplexPolyphaseChannelizerM2.getChannelCount(SAMPLE_RATES[x]));
        }
    }

    @Test
    void vectorFilterMatchesJavaLoopBitForBit()
    {
        Random random = new Random(0x716L);

        for(double sampleRate : SAMPLE_RATES)
        {
            PolyphaseFilterKernel kernel = new PolyphaseFilterKernel(sampleRate);

            for(int mode = 0; mode < 4; mode++)
            {
                float[] input = kernel.getInput(KERNEL_BLOCKS + 7, mode, random);
                PolyphaseFilterKernel.Driver java = kernel.newDriver(kernel.newFilter(Implementation.SCALAR), input);
                PolyphaseFilterKernel.Driver vector = kernel.newDriver(
                    kernel.newFilter(Implementation.VECTOR_SIMD_PREFERRED), input);

                for(int block = 0; block < KERNEL_BLOCKS; block++)
                {
                    float[] expected = java.block().clone();
                    float[] actual = vector.block();
                    assertBitIdentical(expected, actual, "kernel " + kernel.getChannelCount() + " channels, mode " +
                        mode + ", block " + block);
                }
            }
        }
    }

    @Test
    void channelizerOutputIsBitIdenticalWithEverySelection() throws Exception
    {
        for(double sampleRate : SAMPLE_RATES)
        {
            int channelCount = ComplexPolyphaseChannelizerM2.getChannelCount(sampleRate);
            int batches = channelCount <= 8 ? 4 : 2;
            float[] samples = ChannelizerFilterRuns.getSamples(batches * 1024 * channelCount, 0x5EED_7016L);
            long seed = 42 + channelCount;

            List<float[]> java = ChannelizerFilterRuns.run(sampleRate, PolyphaseFilterFactory.SELECTION_JAVA, samples,
                batches, seed);
            List<float[]> vector = ChannelizerFilterRuns.run(sampleRate, PolyphaseFilterFactory.SELECTION_VECTOR,
                samples, batches, seed);
            List<float[]> standard = ChannelizerFilterRuns.run(sampleRate, null, samples, batches, seed);

            assertEquals(batches, java.size(), channelCount + " channels: java batches");
            assertEquals(batches, vector.size(), channelCount + " channels: vector batches");
            assertEquals(batches, standard.size(), channelCount + " channels: default batches");

            for(int batch = 0; batch < batches; batch++)
            {
                assertBitIdentical(java.get(batch), vector.get(batch), "channelizer " + channelCount +
                    " channels, vector vs java, batch " + batch);
                assertBitIdentical(java.get(batch), standard.get(batch), "channelizer " + channelCount +
                    " channels, default vs java, batch " + batch);
            }
        }
    }

    @Test
    void defaultIsVectorFrom256BitsWhenVectorOperationsAreOn()
    {
        assertEquals(Implementation.VECTOR_SIMD_PREFERRED, PolyphaseFilterFactory.getDefault(true, 512)
            .implementation());
        assertEquals(Implementation.VECTOR_SIMD_PREFERRED, PolyphaseFilterFactory.getDefault(true, 256)
            .implementation());
        assertEquals(Implementation.SCALAR, PolyphaseFilterFactory.getDefault(true, 128).implementation());
        assertEquals(Implementation.SCALAR, PolyphaseFilterFactory.getDefault(true, 64).implementation());
        assertEquals(Implementation.SCALAR, PolyphaseFilterFactory.getDefault(false, 512).implementation());
        assertEquals(Implementation.SCALAR, PolyphaseFilterFactory.getDefault(false, 256).implementation());

        //This computer, with the in-memory settings' default of vector operations on
        boolean wide = FloatVector.SPECIES_PREFERRED.vectorBitSize() >= 256;
        assertEquals(wide ? Implementation.VECTOR_SIMD_PREFERRED : Implementation.SCALAR,
            PolyphaseFilterFactory.getDefault().implementation());
    }

    @Test
    void propertySelectsTheFilter()
    {
        PolyphaseFilterFactory.Selection vectorDefault = new PolyphaseFilterFactory.Selection(
            Implementation.VECTOR_SIMD_PREFERRED, "test default");
        PolyphaseFilterFactory.Selection javaDefault = new PolyphaseFilterFactory.Selection(Implementation.SCALAR,
            "test default");

        assertEquals(Implementation.SCALAR, PolyphaseFilterFactory.getSelection("java", () -> vectorDefault)
            .implementation());
        assertEquals(Implementation.SCALAR, PolyphaseFilterFactory.getSelection(" Java ", () -> vectorDefault)
            .implementation());
        assertEquals(Implementation.VECTOR_SIMD_PREFERRED, PolyphaseFilterFactory.getSelection("vector",
            () -> javaDefault).implementation());
        assertEquals(vectorDefault, PolyphaseFilterFactory.getSelection(null, () -> vectorDefault));
        assertEquals(vectorDefault, PolyphaseFilterFactory.getSelection("", () -> vectorDefault));
        assertEquals(vectorDefault, PolyphaseFilterFactory.getSelection("default", () -> vectorDefault));
        assertEquals(javaDefault, PolyphaseFilterFactory.getSelection("no-such-filter", () -> javaDefault));
        //The native experiment (task T7) isn't part of SDRTrunk: its names fall back to the default
        assertEquals(vectorDefault, PolyphaseFilterFactory.getSelection("native", () -> vectorDefault));
    }

    @Test
    void channelizerFilterFollowsTheProperty() throws Exception
    {
        float[] filter = new float[16 * 3];

        assertNull(ChannelizerFilterRuns.withSelection(PolyphaseFilterFactory.SELECTION_JAVA,
            () -> PolyphaseFilterFactory.getChannelizerFilter(filter, 16, 3)), "java selects the built-in loop");
        //The vector filter comes with its start on the Java loop (review finding F1)
        assertInstanceOf(HandOffPolyphaseFilter.class, ChannelizerFilterRuns.withSelection(
            PolyphaseFilterFactory.SELECTION_VECTOR, () -> PolyphaseFilterFactory.getChannelizerFilter(filter, 16, 3)));

        PolyphaseFilter standard = ChannelizerFilterRuns.withSelection(null,
            () -> PolyphaseFilterFactory.getChannelizerFilter(filter, 16, 3));

        if(PolyphaseFilterFactory.getDefault().implementation() == Implementation.VECTOR_SIMD_PREFERRED)
        {
            assertInstanceOf(HandOffPolyphaseFilter.class, standard);
        }
        else
        {
            assertNull(standard);
        }
    }

    @Test
    void eachChannelizerHasItsOwnFilterWithItsOwnTaps() throws Exception
    {
        float[] taps = new float[16 * 3];
        Arrays.fill(taps, 1.0f);
        PolyphaseFilter first = ChannelizerFilterRuns.withSelection(PolyphaseFilterFactory.SELECTION_VECTOR,
            () -> PolyphaseFilterFactory.getChannelizerFilter(taps, 16, 3));
        PolyphaseFilter second = ChannelizerFilterRuns.withSelection(PolyphaseFilterFactory.SELECTION_VECTOR,
            () -> PolyphaseFilterFactory.getChannelizerFilter(taps, 16, 3));
        assertNotSame(first, second);

        //Changing the caller's array afterwards doesn't change the filter
        Arrays.fill(taps, 2.0f);
        float[] samples = new float[16 * 3];
        Arrays.fill(samples, 1.0f);
        float[] accumulator = new float[16];
        first.filter(samples, 0, accumulator);

        for(float value : accumulator)
        {
            assertEquals(3.0f, value);
        }
    }

    @Test
    void filterRejectsWrongSizes()
    {
        assertThrows(IllegalArgumentException.class, () -> new VectorPolyphaseFilter(new float[10], 16, 3));
        assertThrows(IllegalArgumentException.class, () -> new ScalarPolyphaseFilter(new float[0], 0, 3));

        PolyphaseFilter filter = new VectorPolyphaseFilter(new float[16 * 2], 16, 2);
        float[] accumulator = new float[16];
        filter.filter(new float[40], 8, accumulator);
        assertThrows(IndexOutOfBoundsException.class, () -> filter.filter(new float[40], 9, accumulator));
        assertThrows(IndexOutOfBoundsException.class, () -> filter.filter(new float[40], -1, accumulator));
    }

    @Test
    void vectorFilterDoesNotAllocatePerBlock()
    {
        assumeTrue(ChannelizerFilterRuns.isAllocationMeasured(), "JVM doesn't measure thread allocation");

        PolyphaseFilterKernel kernel = new PolyphaseFilterKernel(2_400_000.0);
        float[] input = kernel.getInput(64, 0, new Random(7));
        PolyphaseFilterKernel.Driver vector = kernel.newDriver(kernel.newFilter(Implementation.VECTOR_SIMD_PREFERRED),
            input);
        float[] sink = new float[1];
        double[] bytesPerBlock = ChannelizerFilterRuns.measureAllocatedBytesPerBlock(() -> {
            sink[0] += vector.blocks(10_000);
            return 10_000;
        }, TimeUnit.SECONDS.toNanos(2), 5);

        System.out.println("Vector filter kernel, bytes allocated per block after warm-up: " +
            Arrays.toString(bytesPerBlock));
        double minimum = Arrays.stream(bytesPerBlock).min().orElseThrow();
        assertTrue(minimum <= MAXIMUM_BYTES_PER_BLOCK, "vector filter allocates " + minimum + " bytes per block: " +
            Arrays.toString(bytesPerBlock));
    }

    @Test
    void channelizerWithVectorFilterDoesNotAllocatePerBlock() throws Exception
    {
        assumeTrue(ChannelizerFilterRuns.isAllocationMeasured(), "JVM doesn't measure thread allocation");

        //The default path measures the vector filter once the warm-up has compiled it
        PolyphaseFilterWarmUp warmUp = PolyphaseFilterWarmUp.getInstance();
        assertTrue(warmUp.await(120, TimeUnit.SECONDS), "vector filter warm-up finished");

        for(String selection : new String[]{PolyphaseFilterFactory.SELECTION_JAVA,
            PolyphaseFilterFactory.SELECTION_VECTOR, PolyphaseFilterFactory.SELECTION_DEFAULT})
        {
            ComplexPolyphaseChannelizerM2 channelizer = ChannelizerFilterRuns.createUnstarted(2_400_000.0, selection);
            boolean vector = PolyphaseFilterFactory.getSelection(selection, PolyphaseFilterFactory::getDefault)
                .implementation() == Implementation.VECTOR_SIMD_PREFERRED;
            //20 buffers of 2048 complex samples (one 96-channel block is 48 complex samples)
            float[] samples = ChannelizerFilterRuns.getSamples(20 * 4096, 11);
            List<InterleavedComplexSamples> buffers = new ArrayList<>();

            for(int x = 0; x < 20; x++)
            {
                buffers.add(new InterleavedComplexSamples(
                    Arrays.copyOfRange(samples, x * 4096, (x + 1) * 4096), 0));
            }

            ChannelizerFilterRuns.Round round = ChannelizerFilterRuns.receiveRound(channelizer, buffers);
            double[] bytesPerBlock = ChannelizerFilterRuns.measureAllocatedBytesPerBlock(() -> {
                long blocks = 0;

                for(int x = 0; x < 10; x++)
                {
                    blocks += round.run();
                }

                return blocks;
            }, TimeUnit.SECONDS.toNanos(2), 5);

            System.out.println("Channelizer receive() at 2.4 MSPS with the " + selection + " filter, bytes allocated " +
                "per block after warm-up: " + Arrays.toString(bytesPerBlock));

            if(vector)
            {
                assertTrue(assertInstanceOf(HandOffPolyphaseFilter.class, channelizer.getPolyphaseFilter())
                    .isUsingVector(), selection + ": measured the vector filter (" + warmUp.getSummary() + ")");
                double minimum = Arrays.stream(bytesPerBlock).min().orElseThrow();
                assertTrue(minimum <= MAXIMUM_BYTES_PER_BLOCK, "channelizer with the vector filter allocates " +
                    minimum + " bytes per block: " + Arrays.toString(bytesPerBlock));
            }
        }
    }

    static void assertBitIdentical(float[] expected, float[] actual, String context)
    {
        assertEquals(expected.length, actual.length, context + ": length");

        for(int x = 0; x < expected.length; x++)
        {
            if(Float.floatToRawIntBits(expected[x]) != Float.floatToRawIntBits(actual[x]))
            {
                throw new AssertionError(context + ": index " + x + " expected " + expected[x] + " (0x" +
                    Integer.toHexString(Float.floatToRawIntBits(expected[x])) + ") but was " + actual[x] + " (0x" +
                    Integer.toHexString(Float.floatToRawIntBits(actual[x])) + ")");
            }
        }
    }
}
