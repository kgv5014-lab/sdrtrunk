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

import io.github.dsheirer.vector.calibrate.CalibrationManager;
import io.github.dsheirer.vector.calibrate.Implementation;
import java.util.Locale;
import java.util.function.Supplier;
import jdk.incubator.vector.FloatVector;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/**
 * Chooses and creates the polyphase channelizer's filter (multiply-accumulate) implementation.
 *
 * The default is the Vector API filter (VectorPolyphaseFilter) when the CPU's preferred vector width is at least 256
 * bits and vector operations are turned on in the Performance settings, otherwise the channelizer's built-in Java loop.
 * Both give bit-for-bit identical output; the vector filter takes about half the CPU time.  A channelizer that uses the
 * vector filter starts on the Java loop and switches to the vector filter once a once-per-JVM background warm-up has
 * compiled it and found it faster (HandOffPolyphaseFilter, PolyphaseFilterWarmUp), because uncompiled Vector API code is
 * several times slower than real time.
 *
 * The default is fixed rather than calibrated: a new calibration type would make every existing user's stored
 * calibrations incomplete, which shows the calibration dialog at the next start with windows and runs a blocking
 * calibration before the channels start without windows.  A fixed default keeps startup exactly as it was.
 *
 * The {@link #SELECTION_PROPERTY} system property overrides the default: -Dsdrtrunk.channelizer.filter=java selects the
 * built-in Java loop (the way back to the loop SDRTrunk used before), and =vector selects the vector filter on any CPU.
 */
public final class PolyphaseFilterFactory
{
    private static final Logger LOGGER = LoggerFactory.getLogger(PolyphaseFilterFactory.class);

    /**
     * System property that selects the channelizer filter: java (the built-in Java loop), vector, or default (the same
     * as not setting it).
     */
    public static final String SELECTION_PROPERTY = "sdrtrunk.channelizer.filter";

    public static final String SELECTION_JAVA = "java";
    public static final String SELECTION_VECTOR = "vector";
    public static final String SELECTION_DEFAULT = "default";

    /**
     * Narrowest preferred vector width, in bits, for which the vector filter is the default.  With 128-bit vectors
     * (older CPUs without AVX2, and ARM) its gain hasn't been measured, so the Java loop stays the default there.
     */
    public static final int MINIMUM_DEFAULT_VECTOR_BITS = 256;

    private static boolean sSelectionWarned;

    /**
     * Chosen implementation and why it was chosen, for the log.
     * @param implementation SCALAR (the Java loop) or VECTOR_SIMD_PREFERRED
     * @param reason in plain words
     */
    public record Selection(Implementation implementation, String reason) {}

    private PolyphaseFilterFactory()
    {
    }

    /**
     * Creates the implementation.
     * @param implementation SCALAR or UNCALIBRATED (the Java loop) or VECTOR_SIMD_PREFERRED
     * @param alignedFilter prototype filter rearranged for the inline sample buffer
     * @param subChannelCount number of I/Q sub-channels (2x the channel count)
     * @param tapsPerChannel of the polyphase filter
     * @throws IllegalArgumentException if there is no such implementation
     */
    public static PolyphaseFilter getFilter(Implementation implementation, float[] alignedFilter, int subChannelCount,
                                            int tapsPerChannel)
    {
        return switch(implementation)
        {
            case SCALAR, UNCALIBRATED -> new ScalarPolyphaseFilter(alignedFilter, subChannelCount, tapsPerChannel);
            case VECTOR_SIMD_PREFERRED -> new VectorPolyphaseFilter(alignedFilter, subChannelCount, tapsPerChannel);
            default -> throw new IllegalArgumentException("No polyphase filter implementation for " + implementation);
        };
    }

    /**
     * Default implementation for the vector setting and the CPU's preferred vector width.
     * @param vectorEnabled true when vector operations are turned on in the Performance settings
     * @param preferredVectorBits the CPU's preferred vector width, FloatVector.SPECIES_PREFERRED.vectorBitSize()
     */
    public static Selection getDefault(boolean vectorEnabled, int preferredVectorBits)
    {
        if(!vectorEnabled)
        {
            return new Selection(Implementation.SCALAR, "default: vector operations are turned off in the " +
                "Performance settings");
        }

        if(preferredVectorBits < MINIMUM_DEFAULT_VECTOR_BITS)
        {
            return new Selection(Implementation.SCALAR, "default: this CPU's vectors are " + preferredVectorBits +
                " bits, the vector filter is the default from " + MINIMUM_DEFAULT_VECTOR_BITS + " bits");
        }

        return new Selection(Implementation.VECTOR_SIMD_PREFERRED, "default for " + preferredVectorBits +
            "-bit vectors");
    }

    /**
     * Default implementation for this computer and the Performance settings' vector switch.
     */
    public static Selection getDefault()
    {
        try
        {
            return getDefault(CalibrationManager.getInstance().isVectorEnabled(),
                FloatVector.SPECIES_PREFERRED.vectorBitSize());
        }
        catch(RuntimeException | LinkageError e)
        {
            return new Selection(Implementation.SCALAR, "default: the Vector API is not available (" + e + ")");
        }
    }

    /**
     * Implementation selected by a value of the {@link #SELECTION_PROPERTY} system property.
     * @param selection value of the property, or null when it isn't set
     * @param defaultSelection provides the default, used when the selection is not set, blank, default or unknown
     */
    public static Selection getSelection(String selection, Supplier<Selection> defaultSelection)
    {
        if(selection == null || selection.isBlank())
        {
            return defaultSelection.get();
        }

        return switch(selection.trim().toLowerCase(Locale.ROOT))
        {
            case SELECTION_JAVA -> new Selection(Implementation.SCALAR, "selected with -D" + SELECTION_PROPERTY + "=" +
                SELECTION_JAVA);
            case SELECTION_VECTOR -> new Selection(Implementation.VECTOR_SIMD_PREFERRED, "selected with -D" +
                SELECTION_PROPERTY + "=" + SELECTION_VECTOR);
            case SELECTION_DEFAULT -> defaultSelection.get();
            default -> {
                warnOnce("Unknown channelizer filter [" + selection + "] in system property [" + SELECTION_PROPERTY +
                    "] - expected java, vector or default.  Using the default.");
                yield defaultSelection.get();
            }
        };
    }

    /**
     * Filter for a channelizer, as selected by the {@link #SELECTION_PROPERTY} system property or by default.  Logs one
     * line with the choice.
     * @param alignedFilter prototype filter rearranged for the inline sample buffer
     * @param subChannelCount number of I/Q sub-channels (2x the channel count)
     * @param tapsPerChannel of the polyphase filter
     * @return a new filter for the channelizer (a HandOffPolyphaseFilter, which starts on the Java loop and switches to
     * the vector filter when it is compiled), or null when the channelizer should use its built-in Java loop
     */
    public static PolyphaseFilter getChannelizerFilter(float[] alignedFilter, int subChannelCount, int tapsPerChannel)
    {
        String property = System.getProperty(SELECTION_PROPERTY);
        Selection selection = getSelection(property, PolyphaseFilterFactory::getDefault);

        if(selection.implementation() == Implementation.VECTOR_SIMD_PREFERRED)
        {
            try
            {
                //The Java loop until the JVM's background warm-up has compiled the vector filter (review finding F1)
                boolean vectorSelected = property != null &&
                    property.trim().toLowerCase(Locale.ROOT).equals(SELECTION_VECTOR);
                PolyphaseFilter filter = new HandOffPolyphaseFilter(alignedFilter, subChannelCount, tapsPerChannel,
                    PolyphaseFilterWarmUp.getInstance(), vectorSelected);
                LOGGER.info("Polyphase channelizer filter: " + filter.getDescription() + " (" + selection.reason() + ")");
                return filter;
            }
            catch(RuntimeException | LinkageError e)
            {
                warnOnce("Unable to create the vector channelizer filter - using the Java loop.  Reason: " + e);
                return null;
            }
        }

        LOGGER.info("Polyphase channelizer filter: Java loop (" + selection.reason() + ")");
        return null;
    }

    private static synchronized void warnOnce(String message)
    {
        if(!sSelectionWarned)
        {
            sSelectionWarned = true;
            LOGGER.warn(message);
        }
    }
}
