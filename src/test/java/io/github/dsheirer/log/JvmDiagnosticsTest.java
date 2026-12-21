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

import java.lang.management.ManagementFactory;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.attribute.FileTime;
import java.time.Duration;
import java.time.Instant;
import java.util.List;
import java.util.stream.Stream;
import javax.management.ObjectName;
import jdk.jfr.Recording;
import jdk.jfr.RecordingState;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * Tests the SDRTrunk Plus JVM diagnostics: GC log, flight recording and crash reports, all in a temporary folder.
 */
public class JvmDiagnosticsTest
{
    @TempDir
    Path mTemp;

    private Path folder()
    {
        return mTemp.resolve("app").resolve(JvmDiagnostics.FOLDER_NAME);
    }

    /**
     * ErrorFile value as the launcher sets it: a diagnostics folder in the program folder, with %p for the process id
     */
    private String errorFile()
    {
        return mTemp.resolve("program").resolve("bin") + "/../diagnostics/sdrtrunk-hs_err_pid%p.log";
    }

    private Path dropFolder()
    {
        return mTemp.resolve("program").resolve("diagnostics");
    }

    private static List<String> names(Path folder) throws Exception
    {
        try(Stream<Path> stream = Files.list(folder))
        {
            return stream.map(p -> p.getFileName().toString()).sorted().toList();
        }
    }

    private static void age(Path path, int minutesAgo) throws Exception
    {
        Files.setLastModifiedTime(path, FileTime.from(Instant.now().minus(Duration.ofMinutes(minutesAgo))));
    }

    @Test
    void offSwitchValues()
    {
        assertTrue(JvmDiagnostics.isEnabled(null), "on when the property isn't set");
        assertTrue(JvmDiagnostics.isEnabled("on"));
        assertTrue(JvmDiagnostics.isEnabled(""));
        assertFalse(JvmDiagnostics.isEnabled("off"));
        assertFalse(JvmDiagnostics.isEnabled(" OFF "));
        assertFalse(JvmDiagnostics.isEnabled("false"));
        assertFalse(JvmDiagnostics.isEnabled("no"));
        assertFalse(JvmDiagnostics.isEnabled("0"));
    }

    @Test
    void gcLogAndRecordingStartInTheDiagnosticsFolderWithTheirCaps() throws Exception
    {
        JvmDiagnostics diagnostics = new JvmDiagnostics(folder(), true, errorFile());

        try
        {
            diagnostics.start();

            //Garbage collector log
            Path gcLog = folder().resolve(JvmDiagnostics.GC_LOG_NAME);
            assertEquals(gcLog, diagnostics.getGcLog());
            System.gc();
            assertTrue(Files.size(gcLog) > 0, "GC log has the collection just made");
            assertTrue(Files.readString(gcLog).contains("gc"), "GC log lines");

            //The GC log keeps the current file and 5 older ones: rotate it more often than that
            ObjectName command = new ObjectName("com.sun.management:type=DiagnosticCommand");
            for(int x = 0; x < JvmDiagnostics.GC_LOG_FILE_COUNT + 3; x++)
            {
                ManagementFactory.getPlatformMBeanServer().invoke(command, "vmLog",
                    new Object[]{new String[]{"rotate"}}, new String[]{String[].class.getName()});
            }
            List<String> gcFiles = names(folder()).stream().filter(n -> n.startsWith(JvmDiagnostics.GC_LOG_NAME))
                .toList();
            assertEquals(List.of("gc.log", "gc.log.0", "gc.log.1", "gc.log.2", "gc.log.3", "gc.log.4"), gcFiles);

            //Flight recording
            Recording recording = diagnostics.getRecording();
            assertNotNull(recording);
            assertEquals(RecordingState.RUNNING, recording.getState());
            assertEquals(JvmDiagnostics.RECORDING_NAME, recording.getName());
            assertEquals(Duration.ofDays(2), recording.getMaxAge());
            assertEquals(500L * 1024 * 1024, recording.getMaxSize());
            assertTrue(recording.isToDisk(), "written to disk while running, so a kill leaves the data");
            assertTrue(recording.getDumpOnExit(), "saved on exit");
            assertEquals(folder(), recording.getDestination().getParent());
            assertTrue(recording.getDestination().getFileName().toString().matches("sdrtrunk-\\d{8}-\\d{6}\\.jfr"));
            assertTrue(recording.getSettings().size() > 50, "default settings profile");

            //Working files (repository) of the recording are in the diagnostics folder
            String repository = System.getProperty("jdk.jfr.repository");
            assertNotNull(repository);
            assertEquals(folder().resolve(JvmDiagnostics.RECORDING_REPOSITORY), Path.of(repository).getParent());
            assertTrue(Files.isDirectory(Path.of(repository)));

            //The recording has data
            Path dump = mTemp.resolve("dump.jfr");
            recording.dump(dump);
            assertTrue(Files.size(dump) > 0, "recording data");

            //The crash report folder that the launcher points at is made, since Java doesn't make it
            assertTrue(Files.isDirectory(dropFolder()));
        }
        finally
        {
            diagnostics.stop();
        }

        assertNull(diagnostics.getRecording());
        assertNull(diagnostics.getGcLog());
        //The GC log file is closed: it can be deleted
        Files.delete(folder().resolve(JvmDiagnostics.GC_LOG_NAME));
    }

    @Test
    void anExistingGcLogIsKeptAsAnOlderFile() throws Exception
    {
        Files.createDirectories(folder());
        Files.writeString(folder().resolve(JvmDiagnostics.GC_LOG_NAME), "previous run\n");
        JvmDiagnostics diagnostics = new JvmDiagnostics(folder(), true, null);

        try
        {
            assertTrue(diagnostics.startGcLog());
        }
        finally
        {
            diagnostics.stop();
        }

        assertEquals("previous run\n", Files.readString(folder().resolve("gc.log.0")));
    }

    @Test
    void offSwitchStartsNoGcLogOrRecordingButCollectsCrashReports() throws Exception
    {
        Files.createDirectories(dropFolder());
        Files.writeString(dropFolder().resolve("sdrtrunk-hs_err_pid4242.log"), "invented crash report");
        JvmDiagnostics diagnostics = new JvmDiagnostics(folder(), false, errorFile());

        diagnostics.start();

        assertNull(diagnostics.getGcLog());
        assertNull(diagnostics.getRecording());
        assertEquals(List.of("sdrtrunk-hs_err_pid4242.log"), names(folder()));
        assertEquals(List.of(), names(dropFolder()));
    }

    @Test
    void crashReportsMoveFromTheLauncherFolder() throws Exception
    {
        Files.createDirectories(dropFolder());
        Files.createDirectories(folder());
        Files.writeString(dropFolder().resolve("sdrtrunk-hs_err_pid11.log"), "invented crash report");
        Files.writeString(dropFolder().resolve("hs_err_pid11.jfr"), "invented crash recording");
        Files.writeString(dropFolder().resolve("hs_err_pid11.log"), "another application");
        Files.writeString(dropFolder().resolve("notes.txt"), "not a crash report");
        Files.writeString(folder().resolve("sdrtrunk-hs_err_pid11.log"), "older report with the same process id");

        new JvmDiagnostics(folder(), false, errorFile()).collectCrashReports();

        assertEquals(List.of("sdrtrunk-hs_err_pid11-1.log", "sdrtrunk-hs_err_pid11.log"), names(folder()));
        assertEquals("invented crash report", Files.readString(folder().resolve("sdrtrunk-hs_err_pid11-1.log")));
        assertEquals(List.of("hs_err_pid11.jfr", "hs_err_pid11.log", "notes.txt"), names(dropFolder()));
    }

    @Test
    void noErrorFileOptionLeavesCrashReportsAlone()
    {
        new JvmDiagnostics(folder(), false, null).collectCrashReports();
        assertFalse(Files.exists(dropFolder()));
    }

    @Test
    void onlyTheNewestRecordingsOfEarlierRunsAreKept() throws Exception
    {
        Path repository = folder().resolve(JvmDiagnostics.RECORDING_REPOSITORY);
        Path oldRun = Files.createDirectories(repository.resolve("2026_12_01_10_00_00_100"));
        Files.writeString(oldRun.resolve("2026_12_01_10_00_00.jfr"), "invented");
        Path killedRun = Files.createDirectories(repository.resolve("2026_12_02_10_00_00_200"));
        Files.writeString(killedRun.resolve("2026_12_01_10_00_00.jfr"), "invented");
        Path saved = Files.writeString(folder().resolve("sdrtrunk-20261201-100000.jfr"), "invented");
        Path empty = Files.writeString(folder().resolve("sdrtrunk-20261202-100000.jfr"), "");
        Path crash = Files.writeString(folder().resolve("hs_err_pid300.jfr"), "invented");
        Path other = Files.writeString(folder().resolve("notes.txt"), "kept");
        Files.writeString(repository.resolve(oldRun.getFileName() + ".sdrtrunk"), "2147483647");
        Files.writeString(repository.resolve(killedRun.getFileName() + ".sdrtrunk"), "2147483647");
        Path archive = Files.createDirectories(repository.resolve("archive"));
        Path sentinel = Files.writeString(archive.resolve("keep.txt"), "unrelated");
        Path active = Files.createDirectories(repository.resolve("2026_12_03_10_00_00_300"));
        Path liveChunk = Files.writeString(active.resolve("2026_12_03_10_00_00.jfr"), "live");
        Files.writeString(repository.resolve(active.getFileName() + ".sdrtrunk"),
            Long.toString(ProcessHandle.current().pid()));
        age(active, 80);
        age(archive, 80);
        age(oldRun, 60);
        age(saved, 50);
        age(crash, 40);
        age(empty, 5);
        age(killedRun, 1);

        new JvmDiagnostics(folder(), true, null).deleteOldRecordings();

        assertTrue(Files.exists(killedRun), "newest: data left by a run that was killed");
        assertTrue(Files.exists(crash), "second newest: crash recording");
        assertFalse(Files.exists(empty), "empty file of a killed run");
        assertFalse(Files.exists(saved));
        assertFalse(Files.exists(oldRun));
        assertTrue(Files.exists(other));
        assertTrue(Files.exists(sentinel));
        assertTrue(Files.exists(liveChunk));
    }

    @Test
    void onlyTheNewestCrashReportsAreKept() throws Exception
    {
        Files.createDirectories(folder());
        for(int x = 0; x < JvmDiagnostics.CRASH_REPORTS_KEPT + 3; x++)
        {
            age(Files.writeString(folder().resolve("sdrtrunk-hs_err_pid" + x + ".log"), "invented"), 100 - x);
        }

        new JvmDiagnostics(folder(), false, null).start();

        List<String> names = names(folder());
        assertEquals(JvmDiagnostics.CRASH_REPORTS_KEPT, names.size());
        assertFalse(names.contains("sdrtrunk-hs_err_pid0.log"), "oldest removed");
        assertTrue(names.contains("sdrtrunk-hs_err_pid22.log"), "newest kept");
    }
}
