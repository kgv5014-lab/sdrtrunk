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
 * The channelizer's vector filter with a start on the Java loop: filters with the Java loop (ScalarPolyphaseFilter)
 * until the JVM's background warm-up (PolyphaseFilterWarmUp) has compiled the Vector API filter, then with the vector
 * filter (VectorPolyphaseFilter) from the next block on.  So a channelizer never runs uncompiled Vector API code, which
 * is several times slower than real time for the first second or so after SDRTrunk starts.  Both filters give
 * bit-for-bit the same sums, so the switch doesn't change the output.
 *
 * If the warm-up finds the vector filter faulty, it keeps the Java loop.  If it finds the vector filter not faster than
 * the Java loop, it keeps the Java loop when the vector filter is only the default, and switches anyway when the
 * vector filter was selected with -Dsdrtrunk.channelizer.filter=vector.
 *
 * Each channelizer has its own instance.  Its only changing state is which of its two filters it uses, which changes
 * once; the warm-up outcome it reads is set once and is volatile.  The check costs one field read per block.
 */
public class HandOffPolyphaseFilter extends PolyphaseFilter
{
    private final ScalarPolyphaseFilter mJavaLoop;
    private final VectorPolyphaseFilter mVector;
    private final PolyphaseFilterWarmUp mWarmUp;
    private final boolean mVectorSelected;
    private PolyphaseFilter mActive;
    private boolean mDecided;

    /**
     * Constructs an instance.  See {@link PolyphaseFilter#PolyphaseFilter(float[], int, int)}.
     * @param warmUp of the vector filter, normally PolyphaseFilterWarmUp.getInstance()
     * @param vectorSelected true when the vector filter was selected with the system property, so it is used after
     * the warm-up even if it was not faster there; false when it is only the default
     */
    public HandOffPolyphaseFilter(float[] alignedFilter, int subChannelCount, int tapsPerChannel,
                                  PolyphaseFilterWarmUp warmUp, boolean vectorSelected)
    {
        super(alignedFilter, subChannelCount, tapsPerChannel);
        mJavaLoop = new ScalarPolyphaseFilter(alignedFilter, subChannelCount, tapsPerChannel);
        mVector = new VectorPolyphaseFilter(alignedFilter, subChannelCount, tapsPerChannel);
        mWarmUp = warmUp;
        mVectorSelected = vectorSelected;
        mActive = mJavaLoop;
    }

    @Override
    public void filter(float[] samples, int windowOffset, float[] accumulator)
    {
        if(!mDecided)
        {
            decide();
        }

        mActive.filter(samples, windowOffset, accumulator);
    }

    /**
     * Switches to the vector filter, or stays on the Java loop for good, once the warm-up has finished.
     */
    private void decide()
    {
        switch(mWarmUp.getOutcome())
        {
            case RUNNING -> {
                //Keep the Java loop and check again at the next block
            }
            case VECTOR_FASTER -> {
                mActive = mVector;
                mDecided = true;
            }
            case VECTOR_NOT_FASTER -> {
                mActive = mVectorSelected ? mVector : mJavaLoop;
                mDecided = true;
            }
            default -> {
                mActive = mJavaLoop;
                mDecided = true;
            }
        }
    }

    /**
     * Indicates if the last block used the vector filter: false while the warm-up runs and when it kept the Java loop.
     * Reads only; for tests and logs.
     */
    public boolean isUsingVector()
    {
        return mDecided && mActive == mVector;
    }

    @Override
    public String getDescription()
    {
        return mVector.getDescription() + ", on the Java loop until compiled";
    }
}
