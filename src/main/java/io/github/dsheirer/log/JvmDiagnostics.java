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

import com.sun.management.HotSpotDiagnosticMXBean;
import java.io.IOException;
import java.lang.management.ManagementFactory;
import java.nio.file.DirectoryStream;
import java.nio.file.Files;
import java.nio.file.InvalidPathException;
import java.nio.file.Path;
import java.time.Duration;
import java.time.LocalDateTime;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import javax.management.ObjectName;
import jdk.jfr.Configuration;
import jdk.jfr.Recording;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/**
 * SDRTrunk Plus: Java diagnostics for finding the cause of sample drops, stalls and silent stops.  Writes into a
 * 'diagnostics' folder in the application folder (next to 'logs'):
 * <ul>
 *     <li>gc.log: the garbage collector log with safepoint pauses, rotating over {@link #GC_LOG_FILE_COUNT} older
 *     files of {@link #GC_LOG_FILE_SIZE_MB} MB each.</li>
 *     <li>A continuous flight recording (JFR, 'default' settings, about 1% CPU) kept for {@link #RECORDING_MAX_AGE}
 *     and at most {@link #RECORDING_MAX_SIZE} bytes.  Its data is written to disk in the 'jfr' sub folder while
 *     SDRTrunk runs, so a crash or a kill leaves the last data there, and it is saved as one sdrtrunk-*.jfr file when
 *     SDRTrunk closes.  After a Java crash, Java writes the recording as hs_err_pid*.jfr.</li>
 *     <li>Java crash reports (sdrtrunk-hs_err_pid*.log).  Java can only be told where to write them when it starts, and the
 *     launcher does not know the application folder (a stored preference), so the launcher sends them to a
 *     'diagnostics' folder in the program folder (-XX:ErrorFile in build.gradle) and the next start moves them here.</li>
 * </ul>
 *
 * The garbage collector log and the flight recording can only be started at runtime here, for the same reason: they
 * are started through the DiagnosticCommand MBean (VM.log, JFR.configure) and the jdk.jfr API.  Starting them takes
 * about half a second, so it runs on a background thread and doesn't slow the startup.
 *
 * -D{@value #PROPERTY}=off (for example in the SDR_TRUNK_OPTS environment variable) turns off the garbage collector
 * log and the flight recording.  Crash reports are still collected: they cost nothing until Java crashes.
 */
public class JvmDiagnostics
{
    private static final Logger mLog = LoggerFactory.getLogger(JvmDiagnostics.class);

    /**
     * System property that turns the garbage collector log and the flight recording off: off, false, no or 0.
     */
    public static final String PROPERTY = "sdrtrunk.diagnostics";
    public static final String FOLDER_NAME = "diagnostics";
    public static final String GC_LOG_NAME = "gc.log";
    public static final int GC_LOG_FILE_COUNT = 5;
    public static final int GC_LOG_FILE_SIZE_MB = 20;
    public static final String RECORDING_NAME = "SDRTrunk";
    public static final String RECORDING_SETTINGS = "default";
    public static final Duration RECORDING_MAX_AGE = Duration.ofDays(2);
    public static final long RECORDING_MAX_SIZE = 500L * 1024 * 1024;
    /**
     * Sub folder for the flight recorder's working files (its repository).  Each run makes its own folder in it,
     * which Java removes when SDRTrunk closes normally.
     */
    public static final String RECORDING_REPOSITORY = "jfr";
    /**
     * Recordings of earlier runs that are kept: saved sdrtrunk-*.jfr files, hs_err_pid*.jfr crash recordings and the
     * working folders left by runs that ended in a crash or a kill, together.
     */
    public static final int PREVIOUS_RECORDINGS_KEPT = 2;
    public static final int CRASH_REPORTS_KEPT = 20;

    static final String CRASH_FILE_PREFIX = "sdrtrunk-hs_err_pid";
    static final String RECORDING_FILE_PREFIX = "sdrtrunk-";
    private static final String DIAGNOSTIC_COMMAND = "com.sun.management:type=DiagnosticCommand";
    private static final DateTimeFormatter FILE_TIME = DateTimeFormatter.ofPattern("yyyyMMdd-HHmmss");
    private static final Set<String> OFF_VALUES = Set.of("off", "false", "no", "0", "disabled");

    private final Path mFolder;
    private final boolean mEnabled;
    private final String mErrorFile;
    private Path mGcLog;
    private Recording mRecording;

    /**
     * Constructs an instance
     * @param folder for the diagnostics files
     * @param enabled true to start the garbage collector log and the flight recording
     * @param errorFile value of the JVM's ErrorFile option (where Java writes a crash report), or null
     */
    JvmDiagnostics(Path folder, boolean enabled, String errorFile)
    {
        mFolder = folder.toAbsolutePath().normalize();
        mEnabled = enabled;
        mErrorFile = errorFile;
    }

    /**
     * Starts the diagnostics for the application folder on a background thread.
     * @param applicationRoot folder of the application (the diagnostics folder is made inside it)
     */
    public static void startInBackground(Path applicationRoot)
    {
        JvmDiagnostics diagnostics = new JvmDiagnostics(applicationRoot.resolve(FOLDER_NAME),
            isEnabled(System.getProperty(PROPERTY)), getErrorFileOption());
        Thread thread = new Thread(diagnostics::start, "sdrtrunk diagnostics");
        thread.setDaemon(true);
        thread.start();
    }

    /**
     * Indicates if the property value leaves the garbage collector log and the flight recording on.
     * @param value of the system property, or null when it isn't set
     * @return false for off, false, no, 0 or disabled (any case), true otherwise
     */
    public static boolean isEnabled(String value)
    {
        return value == null || !OFF_VALUES.contains(value.trim().toLowerCase(Locale.ROOT));
    }

    /**
     * Value of the JVM's ErrorFile option, which the launcher sets.
     * @return value or null when it isn't set or can't be read
     */
    static String getErrorFileOption()
    {
        try
        {
            String value = ManagementFactory.getPlatformMXBean(HotSpotDiagnosticMXBean.class)
                .getVMOption("ErrorFile").getValue();
            return value == null || value.isBlank() ? null : value;
        }
        catch(Throwable t)
        {
            return null;
        }
    }

    /**
     * Makes the folders, moves crash reports in, removes old files and starts the garbage collector log and the
     * flight recording (when enabled).  Never throws: a problem is logged and the rest goes on.
     */
    public void start()
    {
        try
        {
            Files.createDirectories(mFolder);
        }
        catch(Exception e)
        {
            mLog.warn("JVM diagnostics: can't make the folder [" + mFolder + "] - no GC log, flight recording or " +
                "crash reports there: " + e);
            return;
        }

        collectCrashReports();
        deleteOldest(list(mFolder, p -> isFile(p) && isCrashReport(p)), CRASH_REPORTS_KEPT);

        if(!mEnabled)
        {
            mLog.info("JVM diagnostics: GC log and flight recording are turned off (-D" + PROPERTY +
                "); Java crash reports go to [" + mFolder + "]");
            return;
        }

        deleteOldRecordings();
        boolean gcLog = startGcLog();
        boolean recording = startRecording();

        mLog.info("JVM diagnostics in [" + mFolder + "]: " +
            (gcLog ? GC_LOG_NAME + " (" + (GC_LOG_FILE_COUNT + 1) + " files of " + GC_LOG_FILE_SIZE_MB +
                " MB at most)" : "no GC log") + ", " +
            (recording ? "flight recording (up to " + RECORDING_MAX_AGE.toDays() + " days or " +
                (RECORDING_MAX_SIZE / 1024 / 1024) + " MB, whichever limit is reached first, saved as " +
                mRecording.getDestination().getFileName() + " when SDRTrunk closes)" : "no flight recording") +
            ", Java crash reports.  Turn off with -D" + PROPERTY + "=off");
    }

    /**
     * Stops the garbage collector log and closes the flight recording without saving it.  Used by the tests; the
     * application leaves both running until it exits (the recording is saved on exit).
     */
    void stop()
    {
        if(mRecording != null)
        {
            mRecording.close();
            mRecording = null;
        }

        if(mGcLog != null)
        {
            try
            {
                diagnosticCommand("vmLog", "output=" + quote("file=" + slashes(mGcLog)), "what=all=off");
            }
            catch(Exception e)
            {
                mLog.warn("JVM diagnostics: can't stop the GC log: " + e);
            }
            mGcLog = null;
        }
    }

    /**
     * @return diagnostics folder
     */
    Path getFolder()
    {
        return mFolder;
    }

    /**
     * @return garbage collector log file when it was started, or null
     */
    Path getGcLog()
    {
        return mGcLog;
    }

    /**
     * @return flight recording when it was started, or null
     */
    Recording getRecording()
    {
        return mRecording;
    }

    /**
     * Makes the folder that the ErrorFile option points to (Java doesn't make it and would write the report into the
     * working folder instead) and moves any crash reports found there into the diagnostics folder.
     */
    void collectCrashReports()
    {
        if(mErrorFile == null)
        {
            return;
        }

        Path dropFolder;

        try
        {
            dropFolder = Path.of(mErrorFile).toAbsolutePath().normalize().getParent();
        }
        catch(InvalidPathException e)
        {
            return;
        }

        if(dropFolder == null)
        {
            return;
        }

        try
        {
            Files.createDirectories(dropFolder);
        }
        catch(Exception e)
        {
            mLog.warn("JVM diagnostics: can't make the crash report folder [" + dropFolder + "]: " + e);
            return;
        }

        if(dropFolder.equals(mFolder))
        {
            return;
        }

        for(Path report : list(dropFolder, p -> isFile(p) && isCrashReport(p)))
        {
            try
            {
                Path target = unusedName(mFolder.resolve(report.getFileName().toString()));
                Files.move(report, target);
                mLog.warn("JVM diagnostics: Java crashed earlier - moved its crash report to [" + target + "]");
            }
            catch(Exception e)
            {
                mLog.warn("JVM diagnostics: can't move the crash report [" + report + "]: " + e);
            }
        }
    }

    /**
     * Removes empty sdrtrunk-*.jfr files (Java makes the file when the recording starts and fills it on exit, so a
     * kill leaves it empty) and keeps only the newest {@link #PREVIOUS_RECORDINGS_KEPT} recordings of earlier runs.
     */
    void deleteOldRecordings()
    {
        for(Path empty : list(mFolder, p -> isFile(p) && isSavedRecording(p) && size(p) == 0))
        {
            delete(empty);
        }

        List<Path> recordings = new ArrayList<>(list(mFolder, p -> isFile(p) &&
            (isSavedRecording(p) || isCrashRecording(p))));
        Path root = mFolder.resolve(RECORDING_REPOSITORY);
        //JFR creates and removes its own subfolder. Keep ownership metadata outside it.
        for(Path marker : list(root, p -> isFile(p) && p.getFileName().toString().endsWith(".sdrtrunk")))
        {
            try
            {
                String name = marker.getFileName().toString();
                Path repository = marker.resolveSibling(name.substring(0, name.length() - ".sdrtrunk".length()));
                if(size(marker) > 20 || !name.matches("[0-9_]+[.]sdrtrunk"))
                {
                    continue;
                }

                long pid = Long.parseLong(Files.readString(marker));
                if(pid <= 0 || ProcessHandle.of(pid).isPresent())
                {
                    continue;
                }

                if(Files.notExists(repository))
                {
                    Files.deleteIfExists(marker);
                }
                else if(Files.isDirectory(repository, java.nio.file.LinkOption.NOFOLLOW_LINKS))
                {
                    recordings.add(repository);
                }
            }
            catch(Exception e)
            {
                mLog.warn("JVM diagnostics: skipping repository marker " + marker + ": " + e);
            }
        }
        deleteOldest(recordings, PREVIOUS_RECORDINGS_KEPT);
    }

    /**
     * Starts the garbage collector log (with safepoint pauses) through the VM.log diagnostic command.
     * @return true if started
     */
    boolean startGcLog()
    {
        Path gcLog = mFolder.resolve(GC_LOG_NAME);

        try
        {
            String result = diagnosticCommand("vmLog", "output=" + quote("file=" + slashes(gcLog)),
                "what=gc*,safepoint", "decorators=time,uptime,level,tags",
                "output_options=" + quote("filecount=" + GC_LOG_FILE_COUNT + ",filesize=" + GC_LOG_FILE_SIZE_MB + "m"));

            if(!Files.exists(gcLog))
            {
                mLog.warn("JVM diagnostics: the GC log didn't start: " + result);
                return false;
            }

            mGcLog = gcLog;
            return true;
        }
        catch(Exception e)
        {
            mLog.warn("JVM diagnostics: can't start the GC log: " + e);
            return false;
        }
    }

    /**
     * Points the flight recorder's working files and its crash recording at the diagnostics folder and starts the
     * continuous recording.
     * @return true if started
     */
    boolean startRecording()
    {
        try
        {
            Path repository = mFolder.resolve(RECORDING_REPOSITORY);
            Files.createDirectories(repository);
            diagnosticCommand("jfrConfigure", "repositorypath=" + quote(slashes(repository)),
                "dumppath=" + quote(slashes(mFolder)));

            Recording recording = new Recording(Configuration.getConfiguration(RECORDING_SETTINGS));
            recording.setName(RECORDING_NAME);
            recording.setToDisk(true);
            recording.setMaxAge(RECORDING_MAX_AGE);
            recording.setMaxSize(RECORDING_MAX_SIZE);
            recording.setDumpOnExit(true);
            recording.setDestination(mFolder.resolve(RECORDING_FILE_PREFIX +
                LocalDateTime.now().format(FILE_TIME) + ".jfr"));
            recording.start();
            mRecording = recording;
            try
            {
                Path actual = Path.of(System.getProperty("jdk.jfr.repository"));
                if(repository.equals(actual.getParent()))
                {
                    Files.writeString(repository.resolve(actual.getFileName() + ".sdrtrunk"),
                        Long.toString(ProcessHandle.current().pid()), java.nio.file.StandardOpenOption.CREATE_NEW);
                }
            }
            catch(Exception e)
            {
                mLog.warn("JVM diagnostics: repository will be excluded from cleanup: " + e);
            }
            return true;
        }
        catch(Throwable t)
        {
            mLog.warn("JVM diagnostics: can't start the flight recording: " + t);
            return false;
        }
    }

    /**
     * Runs a diagnostic command (the same as jcmd) through the DiagnosticCommand MBean.
     * @param operation MBean operation name (vmLog for VM.log, jfrConfigure for JFR.configure)
     * @param arguments of the command
     * @return command output
     */
    private static String diagnosticCommand(String operation, String... arguments) throws Exception
    {
        Object result = ManagementFactory.getPlatformMBeanServer().invoke(new ObjectName(DIAGNOSTIC_COMMAND),
            operation, new Object[]{arguments}, new String[]{String[].class.getName()});
        return result == null ? "" : result.toString().trim();
    }

    private static String quote(String value)
    {
        return "\"" + value + "\"";
    }

    /**
     * Absolute path with forward slashes, which the diagnostic commands accept on every OS.
     */
    private static String slashes(Path path)
    {
        return path.toAbsolutePath().toString().replace('\\', '/');
    }

    private static boolean isCrashReport(Path path)
    {
        String name = path.getFileName().toString();
        return name.matches(CRASH_FILE_PREFIX + "[0-9]+(-[0-9]+)?[.]log");
    }

    private static boolean isCrashRecording(Path path)
    {
        String name = path.getFileName().toString();
        return name.matches("hs_err_pid[0-9]+[.]jfr");
    }

    private static boolean isSavedRecording(Path path)
    {
        String name = path.getFileName().toString();
        return name.startsWith(RECORDING_FILE_PREFIX) && name.endsWith(".jfr");
    }

    private static boolean isFile(Path path)
    {
        return Files.isRegularFile(path, java.nio.file.LinkOption.NOFOLLOW_LINKS);
    }

    private static long size(Path path)
    {
        try
        {
            return Files.size(path);
        }
        catch(IOException e)
        {
            return -1;
        }
    }

    private static long lastModified(Path path)
    {
        try
        {
            return Files.getLastModifiedTime(path).toMillis();
        }
        catch(IOException e)
        {
            return 0;
        }
    }

    /**
     * Entries of a folder that match the filter, or an empty list when the folder is missing.
     */
    private static List<Path> list(Path folder, DirectoryStream.Filter<Path> filter)
    {
        List<Path> paths = new ArrayList<>();

        if(Files.isDirectory(folder))
        {
            try(DirectoryStream<Path> stream = Files.newDirectoryStream(folder, filter))
            {
                stream.forEach(paths::add);
            }
            catch(Exception e)
            {
                mLog.warn("JVM diagnostics: can't list [" + folder + "]: " + e);
            }
        }

        return paths;
    }

    /**
     * Deletes all but the newest (by last modified time) of the files or folders.
     */
    private static void deleteOldest(List<Path> paths, int keep)
    {
        List<Path> sorted = new ArrayList<>(paths);
        sorted.sort(Comparator.comparingLong(JvmDiagnostics::lastModified).reversed());

        for(int x = keep; x < sorted.size(); x++)
        {
            delete(sorted.get(x));
        }
    }

    /**
     * Deletes a file or only JFR chunks from a marked, inactive repository.  Files still in use (for example by another running copy) are
     * left alone.
     */
    private static void delete(Path path)
    {
        try
        {
            if(Files.isDirectory(path, java.nio.file.LinkOption.NOFOLLOW_LINKS))
            {
                for(Path chunk : list(path, p -> isFile(p) && p.getFileName().toString().matches("[0-9_]+[.]jfr")))
                {
                    Files.deleteIfExists(chunk);
                }
                Files.delete(path);
                Files.deleteIfExists(path.resolveSibling(path.getFileName() + ".sdrtrunk"));
            }
            else
            {
                Files.deleteIfExists(path);
            }
        }
        catch(Exception e)
        {
            mLog.info("JVM diagnostics: can't delete the old file [" + path + "]: " + e);
        }
    }

    /**
     * The path, or the path with -1, -2, ... before the extension when a file of that name exists.
     */
    private static Path unusedName(Path path)
    {
        if(!Files.exists(path))
        {
            return path;
        }

        String name = path.getFileName().toString();
        int dot = name.lastIndexOf('.');
        String base = dot > 0 ? name.substring(0, dot) : name;
        String extension = dot > 0 ? name.substring(dot) : "";

        for(int x = 1; ; x++)
        {
            Path candidate = path.resolveSibling(base + "-" + x + extension);

            if(!Files.exists(candidate))
            {
                return candidate;
            }
        }
    }
}
