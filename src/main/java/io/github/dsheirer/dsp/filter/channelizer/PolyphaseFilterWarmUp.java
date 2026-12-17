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
import java.util.Locale;
import java.util.Random;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/**
 * Once-per-JVM warm-up of the Vector API channelizer filter (VectorPolyphaseFilter), on a background thread.
 *
 * Until the JIT compiler has compiled it, Vector API code is many times slower than the plain Java loop and allocates
 * a vector object for every operation: in a fresh JVM, the first quarter second of 2.4 MSPS radio data took 1.5 to 4
 * times real time to filter with the vector filter, against 14-25% with the Java loop (review finding F1 of task T16).
 * So the channelizers never run the vector filter before it is compiled: each starts with the Java loop
 * (HandOffPolyphaseFilter, bit-for-bit the same output), while this warm-up runs the vector filter on scratch data on a
 * daemon thread at minimum priority, off the sample threads.  The warm-up ends when the vector filter, compared in
 * interleaved timed rounds, is faster than the Java loop twice in a row, which only compiled vector code is.  It also
 * checks that both give bit-identical sums.  Then the channelizers switch to the vector filter at their next block.
 *
 * The warm-up starts when the first channelizer that wants the vector filter is created, runs once per JVM, and
 * takes about one to three seconds of one core at the lowest priority.  It holds only its own scratch buffers.
 */
public final class PolyphaseFilterWarmUp
{
    private static final Logger LOGGER = LoggerFactory.getLogger(PolyphaseFilterWarmUp.class);

    /**
     * Name of the warm-up thread.
     */
    public static final String THREAD_NAME = "sdrtrunk polyphase filter warm-up";

    /**
     * Result of the warm-up.
     */
    public enum Outcome
    {
        /**
         * Still warming up: the channelizers use the Java loop.
         */
        RUNNING,
        /**
         * The vector filter is compiled, gives the same sums as the Java loop and is faster: channelizers use it.
         */
        VECTOR_FASTER,
        /**
         * The vector filter gives the same sums but was not faster than the Java loop in any two rounds in a row:
         * channelizers keep the Java loop unless the vector filter was selected with the system property.
         */
        VECTOR_NOT_FASTER,
        /**
         * The vector filter failed or gave different sums: channelizers keep the Java loop.
         */
        FAILED
    }

    /**
     * Live channelizer shape: 2.4 MSPS, 96 channels, 192 I/Q sub-channels, 9 taps per channel.
     */
    static final int LIVE_SUB_CHANNELS = 192;
    static final int TAPS_PER_CHANNEL = 9;

    /**
     * Calls of each filter, cycling through the shapes, before the timed rounds: enough for the JIT compiler to queue
     * the vector filter for full (C2) compilation.
     */
    static final int MINIMUM_CALLS = 20_000;

    /**
     * Calls of each filter per timed round, and the most timed rounds before the warm-up gives up.
     */
    static final int CALLS_PER_ROUND = 2_000;
    static final int MAXIMUM_ROUNDS = 500;

    /**
     * Rounds in a row that the vector filter must win.
     */
    static final int WINS_NEEDED = 2;

    private static PolyphaseFilterWarmUp sInstance;

    private final CountDownLatch mDone = new CountDownLatch(1);
    private volatile Outcome mOutcome = Outcome.RUNNING;
    private volatile String mSummary = "running";

    /**
     * Use getInstance(), or the package-private constructor in tests.
     */
    PolyphaseFilterWarmUp()
    {
    }

    /**
     * The JVM's warm-up, started on its background thread at the first call.
     */
    public static synchronized PolyphaseFilterWarmUp getInstance()
    {
        if(sInstance == null)
        {
            PolyphaseFilterWarmUp warmUp = new PolyphaseFilterWarmUp();
            newThread(warmUp::run).start();
            sInstance = warmUp;
        }

        return sInstance;
    }

    /**
     * Background thread for the warm-up: a daemon, so it never keeps SDRTrunk from exiting, at minimum priority, so
     * it gives way to the sample threads.
     */
    static Thread newThread(Runnable runnable)
    {
        Thread thread = new Thread(runnable, THREAD_NAME);
        thread.setDaemon(true);
        thread.setPriority(Thread.MIN_PRIORITY);
        return thread;
    }

    /**
     * Current outcome: RUNNING until the warm-up has finished.
     */
    public Outcome getOutcome()
    {
        return mOutcome;
    }

    /**
     * Plain-words summary of the warm-up, for logs and benchmark reports.
     */
    public String getSummary()
    {
        return mSummary;
    }

    /**
     * Waits for the warm-up to finish.
     * @return true if it finished in time
     */
    public boolean await(long timeout, TimeUnit unit) throws InterruptedException
    {
        return mDone.await(timeout, unit);
    }

    /**
     * Sets the outcome, once.  Package-private so that tests can drive channelizer filters with a warm-up that they
     * control.
     */
    synchronized void finish(Outcome outcome, String summary)
    {
        if(mOutcome == Outcome.RUNNING && outcome != Outcome.RUNNING)
        {
            mSummary = summary;
            mOutcome = outcome;
            mDone.countDown();
        }
    }

    /**
     * Runs the warm-up on the calling thread (the background thread, or a test's thread) and sets the outcome.
     */
    void run()
    {
        long start = System.nanoTime();

        try
        {
            Outcome outcome;
            String summary;
            Random random = new Random(0x7016L);
            int lanes = VectorPolyphaseFilter.getLaneCount();

            //The live shape, and a shape that also runs the vector filter's single-vector and scalar tail loops, so
            //that the compiled code covers every channel count without recompiling
            Shape[] shapes = {new Shape(LIVE_SUB_CHANNELS, random), new Shape(4 * lanes + lanes + 2, random)};

            for(int call = 0; call < MINIMUM_CALLS; call++)
            {
                Shape shape = shapes[call % shapes.length];
                shape.vector(call);
                shape.scalar(call);
            }

            for(Shape shape : shapes)
            {
                shape.checkIdentical();
            }

            Shape live = shapes[0];
            int wins = 0;
            int round = 0;
            long vectorNanos = 0;
            long javaNanos = 0;

            while(wins < WINS_NEEDED && round < MAXIMUM_ROUNDS)
            {
                long roundStart = System.nanoTime();

                for(int call = 0; call < CALLS_PER_ROUND; call++)
                {
                    live.vector(call);
                }

                long middle = System.nanoTime();

                for(int call = 0; call < CALLS_PER_ROUND; call++)
                {
                    live.scalar(call);
                }

                long roundEnd = System.nanoTime();
                vectorNanos = middle - roundStart;
                javaNanos = roundEnd - middle;
                wins = vectorNanos < javaNanos ? wins + 1 : 0;
                round++;
            }

            for(Shape shape : shapes)
            {
                shape.checkIdentical();
            }

            long millis = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - start);
            String times = String.format(Locale.ROOT, "last round %.0f ns per call against %.0f ns for the " +
                    "Java loop, %d timed rounds, %d ms", vectorNanos / (double)CALLS_PER_ROUND,
                javaNanos / (double)CALLS_PER_ROUND, round, millis);

            if(wins >= WINS_NEEDED)
            {
                outcome = Outcome.VECTOR_FASTER;
                summary = "vector filter compiled and faster than the Java loop (" + times + ")";
            }
            else
            {
                outcome = Outcome.VECTOR_NOT_FASTER;
                summary = "vector filter not faster than the Java loop (" + times + ")";
            }

            finish(outcome, summary);
            LOGGER.info("Polyphase channelizer filter warm-up: " + summary +
                (outcome == Outcome.VECTOR_FASTER ? " - channelizers switch to it now" :
                    " - channelizers keep the Java loop unless the vector filter was selected"));
        }
        catch(Throwable t)
        {
            finish(Outcome.FAILED, "vector filter failed the warm-up: " + t);
            LOGGER.warn("Polyphase channelizer filter warm-up: the vector filter failed (" + t + ") - channelizers " +
                "keep the Java loop");
        }
        finally
        {
            //Never leave a channelizer waiting, whatever happened
            finish(Outcome.FAILED, "warm-up ended without an outcome");
        }
    }

    /**
     * One filter shape with its scratch data and both filters.
     */
    private static final class Shape
    {
        private final VectorPolyphaseFilter mVector;
        private final ScalarPolyphaseFilter mScalar;
        private final float[] mSamples;
        private final float[] mVectorSums;
        private final float[] mScalarSums;
        private final int mSubChannels;
        private final int mOffsets;

        Shape(int subChannels, Random random)
        {
            int length = subChannels * TAPS_PER_CHANNEL;
            float[] filter = new float[length];

            for(int x = 0; x < length; x++)
            {
                filter[x] = random.nextFloat() * 2f - 1f;
            }

            mVector = new VectorPolyphaseFilter(filter, subChannels, TAPS_PER_CHANNEL);
            mScalar = new ScalarPolyphaseFilter(filter, subChannels, TAPS_PER_CHANNEL);
            mSubChannels = subChannels;
            //The window slides by half a block (one block of complex samples is half the sub-channels) as in the
            //channelizer, over a few blocks
            mOffsets = 8;
            mSamples = new float[length + mOffsets * (subChannels / 2)];

            for(int x = 0; x < mSamples.length; x++)
            {
                mSamples[x] = random.nextFloat() * 2f - 1f;
            }

            mVectorSums = new float[subChannels];
            mScalarSums = new float[subChannels];
        }

        private int offset(int call)
        {
            return (call % mOffsets) * (mSubChannels / 2);
        }

        void vector(int call)
        {
            mVector.filter(mSamples, offset(call), mVectorSums);
        }

        void scalar(int call)
        {
            mScalar.filter(mSamples, offset(call), mScalarSums);
        }

        /**
         * Checks that both filters give bit-identical sums for every window.
         */
        void checkIdentical()
        {
            for(int call = 0; call < mOffsets; call++)
            {
                vector(call);
                scalar(call);

                for(int x = 0; x < mSubChannels; x++)
                {
                    if(Float.floatToRawIntBits(mVectorSums[x]) != Float.floatToRawIntBits(mScalarSums[x]))
                    {
                        throw new IllegalStateException("vector sum " + x + " of " + mSubChannels + " sub-channels " +
                            "differs from the Java loop: " + Arrays.toString(new float[]{mVectorSums[x],
                            mScalarSums[x]}));
                    }
                }
            }
        }
    }
}
