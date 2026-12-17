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

import jdk.incubator.vector.FloatVector;
import jdk.incubator.vector.VectorSpecies;

/**
 * Vector API polyphase filter, using the CPU's preferred vector width.  The channelizer's default filter on CPUs with
 * vectors of at least 256 bits (see PolyphaseFilterFactory).
 *
 * Instead of walking every sub-channel for each tap and loading and storing the accumulator each time, it keeps four
 * vectors of sub-channel sums in registers while it walks down the tap rows.  Each product is a separate multiply and
 * add (no FMA), summed in ascending tap order from +0.0 with the sum as the first operand of the add, exactly as the
 * Java loop does, so the output is bit-for-bit identical to the Java loop.
 *
 * Once compiled by the JIT compiler (C2), the vectors live in registers and the filter allocates nothing per call.
 */
public class VectorPolyphaseFilter extends PolyphaseFilter
{
    private static final VectorSpecies<Float> SPECIES = FloatVector.SPECIES_PREFERRED;
    private static final int LANES = SPECIES.length();
    private static final int BLOCK = 4 * LANES;

    /**
     * Constructs an instance.  See {@link PolyphaseFilter#PolyphaseFilter(float[], int, int)}.
     */
    public VectorPolyphaseFilter(float[] alignedFilter, int subChannelCount, int tapsPerChannel)
    {
        super(alignedFilter, subChannelCount, tapsPerChannel);
    }

    @Override
    public void filter(float[] samples, int windowOffset, float[] accumulator)
    {
        final int subChannelCount = mSubChannelCount;
        final int tapsPerChannel = mTapsPerChannel;
        final float[] filter = mFilter;
        int channel = 0;

        //Blocks of four vectors of sub-channel sums
        for(; channel + BLOCK <= subChannelCount; channel += BLOCK)
        {
            FloatVector sum0 = FloatVector.zero(SPECIES);
            FloatVector sum1 = FloatVector.zero(SPECIES);
            FloatVector sum2 = FloatVector.zero(SPECIES);
            FloatVector sum3 = FloatVector.zero(SPECIES);
            int filterOffset = channel;

            for(int tap = 0; tap < tapsPerChannel; tap++)
            {
                int sampleOffset = windowOffset + filterOffset;
                sum0 = sum0.add(FloatVector.fromArray(SPECIES, samples, sampleOffset)
                    .mul(FloatVector.fromArray(SPECIES, filter, filterOffset)));
                sum1 = sum1.add(FloatVector.fromArray(SPECIES, samples, sampleOffset + LANES)
                    .mul(FloatVector.fromArray(SPECIES, filter, filterOffset + LANES)));
                sum2 = sum2.add(FloatVector.fromArray(SPECIES, samples, sampleOffset + 2 * LANES)
                    .mul(FloatVector.fromArray(SPECIES, filter, filterOffset + 2 * LANES)));
                sum3 = sum3.add(FloatVector.fromArray(SPECIES, samples, sampleOffset + 3 * LANES)
                    .mul(FloatVector.fromArray(SPECIES, filter, filterOffset + 3 * LANES)));
                filterOffset += subChannelCount;
            }

            sum0.intoArray(accumulator, channel);
            sum1.intoArray(accumulator, channel + LANES);
            sum2.intoArray(accumulator, channel + 2 * LANES);
            sum3.intoArray(accumulator, channel + 3 * LANES);
        }

        //Remaining whole vectors
        for(; channel + LANES <= subChannelCount; channel += LANES)
        {
            FloatVector sum = FloatVector.zero(SPECIES);
            int filterOffset = channel;

            for(int tap = 0; tap < tapsPerChannel; tap++)
            {
                sum = sum.add(FloatVector.fromArray(SPECIES, samples, windowOffset + filterOffset)
                    .mul(FloatVector.fromArray(SPECIES, filter, filterOffset)));
                filterOffset += subChannelCount;
            }

            sum.intoArray(accumulator, channel);
        }

        //Remaining sub-channels
        for(; channel < subChannelCount; channel++)
        {
            float sum = 0.0f;
            int filterOffset = channel;

            for(int tap = 0; tap < tapsPerChannel; tap++)
            {
                sum += samples[windowOffset + filterOffset] * filter[filterOffset];
                filterOffset += subChannelCount;
            }

            accumulator[channel] = sum;
        }
    }

    /**
     * Vector width that this implementation uses on this CPU.
     */
    public static int getVectorBitSize()
    {
        return SPECIES.vectorBitSize();
    }

    /**
     * Number of floats in one vector on this CPU.
     */
    static int getLaneCount()
    {
        return LANES;
    }

    @Override
    public String getDescription()
    {
        return "Java Vector API " + SPECIES.vectorBitSize() + "-bit, register-blocked";
    }
}
