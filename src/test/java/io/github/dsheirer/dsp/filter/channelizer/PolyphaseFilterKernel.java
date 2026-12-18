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

import io.github.dsheirer.dsp.filter.FilterFactory;
import io.github.dsheirer.dsp.filter.design.FilterDesignException;
import io.github.dsheirer.vector.calibrate.Implementation;
import java.util.Random;

/**
 * The channelizer's filter step on its own, for tests and the benchmark: the prototype filter that
 * ComplexPolyphaseChannelizerM2 designs for a sample rate, and a driver that moves a filter through a sample buffer
 * exactly as the channelizer does (write one block at the window offset, filter the window, move the window one block
 * toward the start of the buffer and copy it back to the end when it reaches the start).
 */
public final class PolyphaseFilterKernel
{
    /**
     * Requested taps per channel, as in PolyphaseChannelManager.POLYPHASE_CHANNELIZER_TAPS_PER_CHANNEL.  The filter
     * designer can increase it.
     */
    public static final int REQUESTED_TAPS_PER_CHANNEL = 9;

    /**
     * Spare blocks in the sample buffer, as in ComplexPolyphaseChannelizerM2.
     */
    private static final int SAMPLE_BUFFER_SPARE_BLOCKS = 32;

    private final double mSampleRate;
    private final int mChannelCount;
    private final int mSubChannelCount;
    private final int mTapsPerChannel;
    private final int mSamplesPerBlock;
    private final int mFilterLength;
    private final float[] mAlignedFilter;

    /**
     * Constructs the kernel for the sample rate, with the channel count and prototype filter that the channelizer
     * designs for that rate.
     */
    public PolyphaseFilterKernel(double sampleRate)
    {
        mSampleRate = sampleRate;
        mChannelCount = ComplexPolyphaseChannelizerM2.getChannelCount(sampleRate);

        float[] taps;

        try
        {
            taps = FilterFactory.getSincM2Channelizer(sampleRate / mChannelCount, mChannelCount,
                REQUESTED_TAPS_PER_CHANNEL, false);
        }
        catch(FilterDesignException fde)
        {
            throw new IllegalStateException("Unable to design the channelizer filter for sample rate " + sampleRate, fde);
        }

        //As in the ComplexPolyphaseChannelizerM2(double, int) constructor
        mTapsPerChannel = taps.length / mChannelCount;
        mSubChannelCount = mChannelCount * 2;
        mSamplesPerBlock = mChannelCount;
        mFilterLength = mSubChannelCount * mTapsPerChannel;
        mAlignedFilter = ComplexPolyphaseChannelizerM2.getAlignedFilter(taps, mChannelCount, mTapsPerChannel);
    }

    /**
     * Creates a filter for this kernel.
     * @param implementation SCALAR (the Java loop) or VECTOR_SIMD_PREFERRED
     */
    public PolyphaseFilter newFilter(Implementation implementation)
    {
        return PolyphaseFilterFactory.getFilter(implementation, mAlignedFilter, mSubChannelCount, mTapsPerChannel);
    }

    /**
     * Creates a driver that filters the input with the filter, one block per call.
     * @param filter created for this kernel
     * @param input samples, read round-robin one block at a time
     */
    public Driver newDriver(PolyphaseFilter filter, float[] input)
    {
        return new Driver(filter, input);
    }

    /**
     * Random input of whole blocks.
     * @param blocks number of blocks
     * @param mode 0: uniform in [-1, 1); 1: with zeros; 2: wide dynamic range; 3: edge values (signed zeros,
     * subnormals, large values)
     */
    public float[] getInput(int blocks, int mode, Random random)
    {
        float[] input = new float[blocks * mSamplesPerBlock];

        for(int x = 0; x < input.length; x++)
        {
            input[x] = switch(mode)
            {
                case 0 -> random.nextFloat() * 2f - 1f;
                case 1 -> random.nextInt(5) == 0 ? 0f : random.nextFloat() * 2f - 1f;
                case 2 -> (random.nextFloat() * 2f - 1f) * (float)Math.pow(10, random.nextInt(30) - 15);
                default -> switch(random.nextInt(6))
                {
                    case 0 -> -0.0f;
                    case 1 -> 0.0f;
                    case 2 -> Float.MIN_VALUE;
                    case 3 -> -Float.MIN_VALUE;
                    case 4 -> random.nextFloat() * 1e6f;
                    default -> random.nextFloat() * 2f - 1f;
                };
            };
        }

        return input;
    }

    /**
     * Moves a filter through a sample buffer exactly as the channelizer does.
     */
    public final class Driver
    {
        private final PolyphaseFilter mFilter;
        private final float[] mInput;
        private final float[] mBuffer = new float[mSamplesPerBlock * SAMPLE_BUFFER_SPARE_BLOCKS + mFilterLength];
        private final float[] mAccumulator = new float[mSubChannelCount];
        private int mWindowOffset = mSamplesPerBlock * SAMPLE_BUFFER_SPARE_BLOCKS;
        private int mInputPointer;

        private Driver(PolyphaseFilter filter, float[] input)
        {
            if(input.length < mSamplesPerBlock)
            {
                throw new IllegalArgumentException("Input must hold at least one block");
            }

            mFilter = filter;
            mInput = input;
        }

        /**
         * Writes the next block of input, filters the window and moves the window.
         * @return sub-channel sums of this block, in an array that is reused by the next call
         */
        public float[] block()
        {
            System.arraycopy(mInput, mInputPointer, mBuffer, mWindowOffset, mSamplesPerBlock);
            mInputPointer += mSamplesPerBlock;

            if(mInputPointer + mSamplesPerBlock > mInput.length)
            {
                mInputPointer = 0;
            }

            mFilter.filter(mBuffer, mWindowOffset, mAccumulator);
            mWindowOffset -= mSamplesPerBlock;

            if(mWindowOffset < 0)
            {
                mWindowOffset = mSamplesPerBlock * SAMPLE_BUFFER_SPARE_BLOCKS;
                System.arraycopy(mBuffer, 0, mBuffer, mWindowOffset + mSamplesPerBlock, mFilterLength - mSamplesPerBlock);
            }

            return mAccumulator;
        }

        /**
         * Runs blocks and returns a value that depends on every output, so the JIT compiler can't drop the work.
         */
        public float blocks(int count)
        {
            float sink = 0f;

            for(int x = 0; x < count; x++)
            {
                float[] output = block();
                sink += output[x % output.length];
            }

            return sink;
        }
    }

    /**
     * Copy of the prototype filter rearranged for the channelizer's inline sample buffer.
     */
    public float[] getAlignedFilter()
    {
        return mAlignedFilter.clone();
    }

    public double getSampleRate()
    {
        return mSampleRate;
    }

    public int getChannelCount()
    {
        return mChannelCount;
    }

    public int getSubChannelCount()
    {
        return mSubChannelCount;
    }

    public int getTapsPerChannel()
    {
        return mTapsPerChannel;
    }

    public int getSamplesPerBlock()
    {
        return mSamplesPerBlock;
    }
}
