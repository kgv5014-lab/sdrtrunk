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

import java.util.Arrays;

/**
 * Java loop polyphase filter.  The loop is the same loop as the built-in loop in ComplexPolyphaseChannelizerM2.process()
 * (which the channelizer uses when -Dsdrtrunk.channelizer.filter=java selects the Java loop), so it is the reference
 * that the vector implementation is verified and benchmarked against.
 */
public class ScalarPolyphaseFilter extends PolyphaseFilter
{
    /**
     * Constructs an instance.  See {@link PolyphaseFilter#PolyphaseFilter(float[], int, int)}.
     */
    public ScalarPolyphaseFilter(float[] alignedFilter, int subChannelCount, int tapsPerChannel)
    {
        super(alignedFilter, subChannelCount, tapsPerChannel);
    }

    @Override
    public void filter(float[] samples, int windowOffset, float[] accumulator)
    {
        final int subChannelCount = mSubChannelCount;
        final int tapsPerChannel = mTapsPerChannel;
        final float[] inlineSamples = samples;
        final float[] inlineFilter = mFilter;

        //Same loop as ComplexPolyphaseChannelizerM2.process()
        Arrays.fill(accumulator, 0, subChannelCount, 0.0f);

        for(int tap = 0; tap < tapsPerChannel; tap++)
        {
            final int tapOffset = tap * subChannelCount;

            for(int channel = 0; channel < subChannelCount; channel++)
            {
                final int index = tapOffset + channel;
                accumulator[channel] += inlineSamples[windowOffset + index] * inlineFilter[index];
            }
        }
    }

    @Override
    public String getDescription()
    {
        return "Java loop";
    }
}
