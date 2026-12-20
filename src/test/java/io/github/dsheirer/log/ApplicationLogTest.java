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

package io.github.dsheirer.log;

import ch.qos.logback.classic.Level;
import ch.qos.logback.classic.LoggerContext;
import io.github.dsheirer.settings.Settings;
import java.nio.file.Files;
import java.nio.file.Path;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * Tests the application log level (SDRTrunk Plus: INFO instead of ALL) with the log in a temporary folder and the
 * settings in memory (the Gradle test task uses MemoryPreferencesFactory).
 */
public class ApplicationLogTest
{
    @TempDir
    Path mTemp;

    @Test
    void logLevelIsInfoAndInfoLinesAreWritten() throws Exception
    {
        Settings settings = new Settings();
        settings.getDirectorySettings().setDirectoryApplicationRoot(mTemp);
        ApplicationLog applicationLog = new ApplicationLog(settings);
        Logger logger = LoggerFactory.getLogger("io.github.dsheirer.test.InventedComponent");
        Logger calibration = LoggerFactory.getLogger("io.github.dsheirer.vector.calibrate.CalibrationManager");

        try
        {
            applicationLog.start();

            LoggerContext context = (LoggerContext)LoggerFactory.getILoggerFactory();
            assertEquals(Level.INFO, context.getLogger(Logger.ROOT_LOGGER_NAME).getLevel());
            assertFalse(logger.isDebugEnabled(), "debug messages are not built");
            assertFalse(logger.isTraceEnabled());
            assertTrue(logger.isInfoEnabled());
            assertTrue(calibration.isDebugEnabled(), "logback.xml keeps the calibration summary");

            logger.info("invented info line");
            logger.warn("invented warning line");
            logger.error("invented error line");
            logger.debug("invented debug line");
            logger.trace("invented trace line");
            calibration.debug("invented calibration summary");
        }
        finally
        {
            applicationLog.stop();
            settings.getDirectorySettings().resetDirectoryApplicationRoot();
        }

        String log = Files.readString(mTemp.resolve("logs").resolve("sdrtrunk_app.log"));
        assertTrue(log.contains("INFO  i.g.d.test.InventedComponent - invented info line"), log);
        assertTrue(log.contains("WARN  i.g.d.test.InventedComponent - invented warning line"));
        assertTrue(log.contains("ERROR i.g.d.test.InventedComponent - invented error line"));
        assertTrue(log.contains("DEBUG i.g.d.v.c.CalibrationManager - invented calibration summary"));
        assertFalse(log.contains("invented debug line"));
        assertFalse(log.contains("invented trace line"));
        assertTrue(log.contains("Application Log:"), "start-up lines are INFO and still written");
    }
}
