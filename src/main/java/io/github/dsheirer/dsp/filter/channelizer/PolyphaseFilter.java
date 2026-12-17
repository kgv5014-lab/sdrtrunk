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

/**
 * Multiply-accumulate (filter) step of the polyphase channelizer (ComplexPolyphaseChannelizerM2).
 *
 * The sample buffer layout is the channelizer's: a window of (subChannelCount * tapsPerChannel) floats that starts at a
 * window offset inside a larger sample buffer, aligned with the rearranged prototype filter of the same length.  For
 * each sub-channel c, the filter step computes the sum over the taps t, in ascending tap order and starting from +0.0,
 * of samples[windowOffset + t * subChannelCount + c] * filter[t * subChannelCount + c], with a separate float multiply
 * and add for each product.  Every implementation gives bit-for-bit the same result as the channelizer's Java loop.
 *
 * The Java loop and vector instances hold only their own copy of the filter and the sizes, all final, and no per-call
 * state, so they don't allocate per call and are safe to use from any thread.  HandOffPolyphaseFilter, which the
 * channelizer uses for the vector filter, also remembers once which of the two it uses.  Each channelizer creates its
 * own instance.
 *
 * First written for the channelizer experiment in task T7 and made the channelizer's default in task T16.
 */
public abstract class PolyphaseFilter
{
    protected final float[] mFilter;
    protected final int mSubChannelCount;
    protected final int mTapsPerChannel;
    protected final int mFilterLength;

    /**
     * Constructs an instance
     * @param alignedFilter prototype filter rearranged for the inline sample buffer, length subChannelCount *
     * tapsPerChannel (see ComplexPolyphaseChannelizerM2.getAlignedFilter()).  The instance keeps its own copy.
     * @param subChannelCount number of I/Q sub-channels (2x the channel count)
     * @param tapsPerChannel of the polyphase filter
     */
    protected PolyphaseFilter(float[] alignedFilter, int subChannelCount, int tapsPerChannel)
    {
        if(subChannelCount < 1 || tapsPerChannel < 1)
        {
            throw new IllegalArgumentException("Sub-channel count and taps per channel must be positive");
        }

        mSubChannelCount = subChannelCount;
        mTapsPerChannel = tapsPerChannel;
        mFilterLength = Math.multiplyExact(subChannelCount, tapsPerChannel);

        if(alignedFilter.length != mFilterLength)
        {
            throw new IllegalArgumentException("Filter length [" + alignedFilter.length + "] must be sub-channel count " +
                "x taps per channel [" + mFilterLength + "]");
        }

        mFilter = alignedFilter.clone();
    }

    /**
     * Filters the window of the sample buffer that starts at the window offset into the accumulator.
     * @param samples buffer, at least windowOffset + filter length long
     * @param windowOffset of the window in the sample buffer
     * @param accumulator to receive one value per sub-channel, at least the sub-channel count long.  The first
     * sub-channel count values are fully overwritten.
     */
    public abstract void filter(float[] samples, int windowOffset, float[] accumulator);

    /**
     * Short description of the implementation, for logs and benchmark reports.
     */
    public abstract String getDescription();

    public int getSubChannelCount()
    {
        return mSubChannelCount;
    }

    public int getTapsPerChannel()
    {
        return mTapsPerChannel;
    }

    public int getFilterLength()
    {
        return mFilterLength;
    }
}
