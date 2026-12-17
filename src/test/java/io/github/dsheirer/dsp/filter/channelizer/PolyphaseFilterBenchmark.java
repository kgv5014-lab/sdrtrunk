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

import io.github.dsheirer.sample.complex.InterleavedComplexSamples;
import io.github.dsheirer.vector.calibrate.Implementation;
import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStreamReader;
import java.lang.management.ManagementFactory;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Locale;
import java.util.Random;
import java.util.concurrent.TimeUnit;
import jdk.incubator.vector.FloatVector;

/**
 * Channelizer filter benchmark (task T16), Java only: the channelizer's Java loop against the Vector API filter that
 * is now its default.  Run with the channelizerFilterBenchmark Gradle task, which writes the report to
 * build/channelizer-filter-benchmark.txt.
 *
 * <ol>
 *     <li>Kernel: the filter step alone, driven exactly as the channelizer drives it, with both filters in this JVM.
 *     Each is warmed up, then they are timed in interleaved rounds whose order rotates every round, so CPU clock,
 *     temperature and background load changes fall evenly on both.  Reports the median and spread.</li>
 *     <li>Channelizer: receive() of a whole channelizer at 2.4 MSPS (copying, filtering and reordering each block; the
 *     IFFT runs on another thread and is the same for both), each selection in its own forked JVM so that the JIT
 *     compiler's profiles of shared call sites are not mixed.  The forks run in A B B A order.  Each fork also measures
 *     the bytes allocated per block.  The vector fork times only after the vector filter's warm-up has finished.</li>
 *     <li>Startup: the first four seconds of 2.4 MSPS radio data in a fresh JVM, in buffers of 2048 complex samples
 *     given in real time a quarter second at a time (the time to process each quarter second is measured), for the Java loop, the vector filter used from the first block (vector-direct, before review
 *     finding F1 was fixed) and the vector filter as SDRTrunk uses it (on the Java loop until the background warm-up
 *     has compiled it).  Each in its own fresh JVM.</li>
 * </ol>
 *
 * Every run checks first that the two filters give bit-identical output.  It reads no settings: it uses the in-memory
 * preferences, and starts no tuner.
 *
 * System properties (Gradle: -Pbenchmark.name=value): benchmark.quick=true for a short smoke run,
 * benchmark.rounds, benchmark.roundMillis, benchmark.warmupMillis, benchmark.forks (per selection),
 * benchmark.sampleRates (comma separated, kernel only).
 */
public class PolyphaseFilterBenchmark
{
    private static final String MEMORY_PREFERENCES = "io.github.dsheirer.settings.MemoryPreferencesFactory";
    private static final String CHILD = "--channelizer-child";
    private static final String COLD_CHILD = "--channelizer-cold-child";
    private static final String RESULT = "RESULT";
    private static final String COLD = "COLD";
    /**
     * Startup selection of the benchmark only: the vector filter from the first block, without the warm-up hand-off.
     */
    private static final String VECTOR_DIRECT = "vector-direct";
    private static final int COLD_QUARTERS = 16;
    private static final int COLD_BUFFER_COMPLEX_SAMPLES = 2048;
    private static final double LIVE_SAMPLE_RATE = 2_400_000.0;
    private static final int LIVE_TUNERS = 4;
    /**
     * Receives the kernel output so the JIT compiler can't drop the work.
     */
    private static volatile float sSink;

    private final boolean mQuick = Boolean.getBoolean("benchmark.quick");
    private final int mRounds = Integer.getInteger("benchmark.rounds", mQuick ? 5 : 15);
    private final long mRoundNanos = TimeUnit.MILLISECONDS.toNanos(Integer.getInteger("benchmark.roundMillis",
        mQuick ? 100 : 400));
    private final long mWarmupNanos = TimeUnit.MILLISECONDS.toNanos(Integer.getInteger("benchmark.warmupMillis",
        mQuick ? 1000 : 3000));
    private final int mForks = Integer.getInteger("benchmark.forks", mQuick ? 1 : 2);
    private final StringBuilder mReport = new StringBuilder();

    /**
     * Statistics of a set of measurements.
     */
    record Stats(double median, double minimum, double maximum, double lowerQuartile, double upperQuartile)
    {
        static Stats of(double[] values)
        {
            double[] sorted = values.clone();
            Arrays.sort(sorted);
            return new Stats(percentile(sorted, 0.5), sorted[0], sorted[sorted.length - 1], percentile(sorted, 0.25),
                percentile(sorted, 0.75));
        }

        private static double percentile(double[] sorted, double fraction)
        {
            double position = fraction * (sorted.length - 1);
            int lower = (int)Math.floor(position);
            int upper = (int)Math.ceil(position);
            return sorted[lower] + (sorted[upper] - sorted[lower]) * (position - lower);
        }

        /**
         * Spread: (maximum - minimum) / median, in percent.
         */
        double spreadPercent()
        {
            return 100.0 * (maximum - minimum) / median;
        }

        String format()
        {
            return String.format(Locale.ROOT, "median %.1f ns, IQR %.1f-%.1f, min %.1f, max %.1f (spread %.1f%%)",
                median, lowerQuartile, upperQuartile, minimum, maximum, spreadPercent());
        }
    }

    public static void main(String[] args) throws Exception
    {
        //Never read or change the user's settings, whatever the launcher set
        System.setProperty("java.util.prefs.PreferencesFactory", MEMORY_PREFERENCES);

        if(args.length > 0 && args[0].equals(CHILD))
        {
            new PolyphaseFilterBenchmark().child(args[1], Double.parseDouble(args[2]));
            return;
        }

        if(args.length > 0 && args[0].equals(COLD_CHILD))
        {
            new PolyphaseFilterBenchmark().coldChild(args[1], Double.parseDouble(args[2]));
            return;
        }

        Path report = Path.of(args.length > 0 ? args[0] : "build/channelizer-filter-benchmark.txt");
        new PolyphaseFilterBenchmark().run(report);
    }

    private void line(String text)
    {
        System.out.println(text);
        mReport.append(text).append(System.lineSeparator());
    }

    private void run(Path reportPath) throws Exception
    {
        line("Channelizer filter benchmark (T16): Java loop vs Vector API filter");
        line("Date: " + LocalDateTime.now().withNano(0));
        line("Java: " + Runtime.version() + " (" + System.getProperty("java.vm.name") + "), " +
            System.getProperty("os.name") + " " + System.getProperty("os.arch") + ", " +
            Runtime.getRuntime().availableProcessors() + " logical processors");
        String cpu = System.getenv("PROCESSOR_IDENTIFIER");
        line("CPU: " + (cpu != null ? cpu : "unknown") + ", preferred vector width " +
            FloatVector.SPECIES_PREFERRED.vectorBitSize() + " bits");
        line("Default channelizer filter here: " + PolyphaseFilterFactory.getDefault().implementation() + " (" +
            PolyphaseFilterFactory.getDefault().reason() + ")");
        line("JVM options: " + ManagementFactory.getRuntimeMXBean().getInputArguments());
        line(String.format(Locale.ROOT, "Settings: %d rounds of %d ms after %d ms warm-up each, %d fork(s) per " +
                "selection%s", mRounds, TimeUnit.NANOSECONDS.toMillis(mRoundNanos),
            TimeUnit.NANOSECONDS.toMillis(mWarmupNanos), mForks, mQuick ? " (QUICK smoke run: numbers are rough)" : ""));
        line("Measurements on a busy PC are noisy: compare medians, and treat differences inside the spread as noise.");
        line("");

        String rates = System.getProperty("benchmark.sampleRates", String.valueOf(LIVE_SAMPLE_RATE));
        List<Double> sampleRates = new ArrayList<>();

        for(String rate : rates.split(","))
        {
            if(!rate.isBlank())
            {
                sampleRates.add(Double.parseDouble(rate.trim()));
            }
        }

        line("1. Kernel: filter step alone (both filters in this JVM, interleaved rounds)");
        line("");

        for(double sampleRate : sampleRates)
        {
            kernel(sampleRate);
        }

        line("2. Whole channelizer receive() at 2.4 MSPS, each selection in its own JVM (A B B A order)");
        line("   receive() copies, filters and reorders each block; the IFFT runs on another thread and is the same " +
            "for both.");
        line("");
        channelizer();

        line("");
        line("3. Startup: the first 4 seconds of 2.4 MSPS radio data in a fresh JVM, given in real time a quarter " +
            "second at a time: time to process each quarter second, and percent of real time");
        line("   vector-direct is the vector filter from the first block (before review finding F1 was fixed); vector " +
            "is the Java loop until the background warm-up has compiled the vector filter, as SDRTrunk runs it.");
        line("");
        coldStart();

        Files.createDirectories(reportPath.toAbsolutePath().getParent());
        Files.writeString(reportPath, mReport.toString(), StandardCharsets.UTF_8);
        System.out.println("Report written to " + reportPath.toAbsolutePath());
    }

    /**
     * Blocks per second of one tuner: each block is half the channel count of complex samples.
     */
    private static double getBlocksPerSecond(double sampleRate, int channelCount)
    {
        return sampleRate / (channelCount / 2.0);
    }

    private void kernel(double sampleRate)
    {
        PolyphaseFilterKernel kernel = new PolyphaseFilterKernel(sampleRate);
        int channelCount = kernel.getChannelCount();
        double blocksPerSecond = getBlocksPerSecond(sampleRate, channelCount);
        float[] input = kernel.getInput(256 + 3, 0, new Random(2766));

        //Bit-identity first
        PolyphaseFilterKernel.Driver javaCheck = kernel.newDriver(kernel.newFilter(Implementation.SCALAR), input);
        PolyphaseFilterKernel.Driver vectorCheck = kernel.newDriver(
            kernel.newFilter(Implementation.VECTOR_SIMD_PREFERRED), input);
        long mismatches = 0;

        for(int block = 0; block < 1000; block++)
        {
            float[] expected = javaCheck.block().clone();
            float[] actual = vectorCheck.block();

            for(int x = 0; x < expected.length; x++)
            {
                if(Float.floatToRawIntBits(expected[x]) != Float.floatToRawIntBits(actual[x]))
                {
                    mismatches++;
                }
            }
        }

        line(String.format(Locale.ROOT, "Sample rate %.0f: %d channels, %d taps per channel, %d complex samples per " +
                "block, %.0f blocks per second per tuner", sampleRate, channelCount, kernel.getTapsPerChannel(),
            channelCount / 2, blocksPerSecond));
        line("  Bit-identity over 1000 blocks: " + (mismatches == 0 ? "identical" : mismatches + " VALUES DIFFER"));

        String[] names = {"Java loop", kernel.newFilter(Implementation.VECTOR_SIMD_PREFERRED).getDescription()};
        PolyphaseFilterKernel.Driver[] drivers = {
            kernel.newDriver(kernel.newFilter(Implementation.SCALAR), input),
            kernel.newDriver(kernel.newFilter(Implementation.VECTOR_SIMD_PREFERRED), input)};
        float sink = 0;

        for(PolyphaseFilterKernel.Driver driver : drivers)
        {
            long end = System.nanoTime() + mWarmupNanos;

            while(System.nanoTime() < end)
            {
                sink += driver.blocks(1000);
            }
        }

        double[][] nanosPerBlock = new double[drivers.length][mRounds];

        for(int round = 0; round < mRounds; round++)
        {
            for(int x = 0; x < drivers.length; x++)
            {
                int index = (round + x) % drivers.length;
                long blocks = 0;
                long start = System.nanoTime();
                long end = start + mRoundNanos;
                long now;

                do
                {
                    sink += drivers[index].blocks(1000);
                    blocks += 1000;
                    now = System.nanoTime();
                }
                while(now < end);

                nanosPerBlock[index][round] = (now - start) / (double)blocks;
            }
        }

        Stats java = Stats.of(nanosPerBlock[0]);
        Stats vector = Stats.of(nanosPerBlock[1]);
        resultLines(names[0], java, channelCount, blocksPerSecond);
        resultLines(names[1], vector, channelCount, blocksPerSecond);
        line(String.format(Locale.ROOT, "  Speedup (median Java / median vector): %.2fx  (range %.2fx-%.2fx from " +
                "the slowest and fastest rounds)", java.median() / vector.median(), java.minimum() / vector.maximum(),
            java.maximum() / vector.minimum()));
        sSink = sink;
        line("");
    }

    private void resultLines(String name, Stats stats, int channelCount, double blocksPerSecond)
    {
        double complexPerBlock = channelCount / 2.0;
        double share = stats.median() * blocksPerSecond / 1e9;
        line(String.format(Locale.ROOT, "  %-45s %8.1f ns/block %7.2f ns/complex sample  %5.2f%% of one core per " +
                "tuner, %5.2f%% for %d tuners", name, stats.median(), stats.median() / complexPerBlock, share * 100,
            share * 100 * LIVE_TUNERS, LIVE_TUNERS));
        line("      " + stats.format());
    }

    /**
     * Forks one JVM per selection and run, in A B B A order, and reports the results.
     */
    private void channelizer() throws Exception
    {
        String[] selections = {PolyphaseFilterFactory.SELECTION_JAVA, PolyphaseFilterFactory.SELECTION_VECTOR};
        List<String> order = new ArrayList<>();

        for(int fork = 0; fork < mForks; fork++)
        {
            if(fork % 2 == 0)
            {
                order.add(selections[0]);
                order.add(selections[1]);
            }
            else
            {
                order.add(selections[1]);
                order.add(selections[0]);
            }
        }

        List<List<Double>> medians = List.of(new ArrayList<>(), new ArrayList<>());
        List<List<Double>> allocations = List.of(new ArrayList<>(), new ArrayList<>());
        int channelCount = ComplexPolyphaseChannelizerM2.getChannelCount(LIVE_SAMPLE_RATE);
        double blocksPerSecond = getBlocksPerSecond(LIVE_SAMPLE_RATE, channelCount);

        for(String selection : order)
        {
            String[] result = fork(CHILD, RESULT, selection, LIVE_SAMPLE_RATE);
            int index = selection.equals(selections[0]) ? 0 : 1;
            //RESULT selection description median min max q1 q3 bytesPerBlock
            Stats stats = new Stats(Double.parseDouble(result[3]), Double.parseDouble(result[4]),
                Double.parseDouble(result[5]), Double.parseDouble(result[6]), Double.parseDouble(result[7]));
            double bytes = Double.parseDouble(result[8]);
            medians.get(index).add(stats.median());
            allocations.get(index).add(bytes);
            line("  Fork, -D" + PolyphaseFilterFactory.SELECTION_PROPERTY + "=" + selection + " (" +
                result[2].replace('_', ' ') + "):");
            resultLines("receive()", stats, channelCount, blocksPerSecond);
            line(String.format(Locale.ROOT, "      allocated %.3f bytes per block after warm-up", bytes));
        }

        double java = median(medians.get(0));
        double vector = median(medians.get(1));
        line("");
        line(String.format(Locale.ROOT, "  Channelizer receive() at 2.4 MSPS, median of the forks' medians: Java loop " +
                "%.1f ns/block (%.2f%% of a core per tuner, %.2f%% for %d tuners), vector %.1f ns/block (%.2f%%, " +
                "%.2f%%); speedup %.2fx", java, java * blocksPerSecond / 1e7, java * blocksPerSecond / 1e7 * LIVE_TUNERS,
            LIVE_TUNERS, vector, vector * blocksPerSecond / 1e7, vector * blocksPerSecond / 1e7 * LIVE_TUNERS,
            java / vector));
        line(String.format(Locale.ROOT, "  Bytes allocated per block: Java loop %s, vector %s",
            allocations.get(0), allocations.get(1)));
    }

    private static double median(List<Double> values)
    {
        return Stats.of(values.stream().mapToDouble(Double::doubleValue).toArray()).median();
    }

    /**
     * Runs a child JVM with the same JVM options and class path, with the filter selection property set.
     * @return the child's RESULT line, split on spaces
     */
    private String[] fork(String mode, String tag, String selection, double sampleRate) throws IOException,
        InterruptedException
    {
        String java = ProcessHandle.current().info().command().orElse(Path.of(System.getProperty("java.home"), "bin",
            "java").toString());
        List<String> options = new ArrayList<>();

        for(String argument : ManagementFactory.getRuntimeMXBean().getInputArguments())
        {
            //Not the selection, debugger or agents of this JVM
            if(!argument.startsWith("-D" + PolyphaseFilterFactory.SELECTION_PROPERTY) &&
                !argument.startsWith("-agentlib") && !argument.startsWith("-javaagent") &&
                !argument.startsWith("-Djava.util.prefs.PreferencesFactory"))
            {
                options.add(argument);
            }
        }

        options.add("-Djava.util.prefs.PreferencesFactory=" + MEMORY_PREFERENCES);
        //vector-direct is a channelizer with the Java loop selected whose filter the child replaces
        options.add("-D" + PolyphaseFilterFactory.SELECTION_PROPERTY + "=" + (selection.equals(VECTOR_DIRECT) ?
            PolyphaseFilterFactory.SELECTION_JAVA : selection));

        for(String name : List.of("benchmark.quick", "benchmark.rounds", "benchmark.roundMillis",
            "benchmark.warmupMillis"))
        {
            if(System.getProperty(name) != null)
            {
                options.add("-D" + name + "=" + System.getProperty(name));
            }
        }

        options.add("-cp");
        options.add(System.getProperty("java.class.path"));

        //The class path can be longer than a Windows command line, so the options go in an argument file
        Path argumentFile = Files.createTempFile("channelizer-benchmark", ".args");

        try
        {
            StringBuilder sb = new StringBuilder();

            for(String option : options)
            {
                sb.append('"').append(option.replace("\\", "\\\\").replace("\"", "\\\"")).append('"')
                    .append(System.lineSeparator());
            }

            Files.writeString(argumentFile, sb.toString(), StandardCharsets.UTF_8);

            List<String> command = new ArrayList<>();
            command.add(java);
            command.add("@" + argumentFile.toAbsolutePath());
            command.add(PolyphaseFilterBenchmark.class.getName());
            command.add(mode);
            command.add(selection);
            command.add(String.valueOf(sampleRate));

            Process process = new ProcessBuilder(command).redirectErrorStream(true).start();
            String[] result = null;

            try(BufferedReader reader = new BufferedReader(new InputStreamReader(process.getInputStream(),
                StandardCharsets.UTF_8)))
            {
                String text;

                while((text = reader.readLine()) != null)
                {
                    if(text.startsWith(tag + " "))
                    {
                        result = text.split(" ");
                    }
                    else
                    {
                        System.out.println("    [" + selection + "] " + text);
                    }
                }
            }

            int exit = process.waitFor();

            if(exit != 0 || result == null)
            {
                throw new IllegalStateException("Benchmark fork for [" + selection + "] failed with exit code " + exit);
            }

            return result;
        }
        finally
        {
            Files.deleteIfExists(argumentFile);
        }
    }

    /**
     * Child JVM: times receive() of a channelizer created with the filter selection property that the parent set, and
     * prints one RESULT line.
     */
    private void child(String selection, double sampleRate) throws Exception
    {
        //Created with the property as given on this JVM's command line, like SDRTrunk
        ComplexPolyphaseChannelizerM2 channelizer = new ComplexPolyphaseChannelizerM2(sampleRate,
            ChannelizerFilterRuns.TAPS_PER_CHANNEL);
        int channelCount = channelizer.getChannelCount();

        //64 buffers of 8192 complex samples, a whole number of blocks in total
        int bufferLength = 2 * 8192;
        int buffers = 64;
        int total = (bufferLength * buffers) / channelCount * channelCount;
        float[] samples = ChannelizerFilterRuns.getSamples(total, 7016);
        List<InterleavedComplexSamples> list = new ArrayList<>();

        for(int pointer = 0; pointer < total; pointer += bufferLength)
        {
            list.add(new InterleavedComplexSamples(Arrays.copyOfRange(samples, pointer,
                Math.min(total, pointer + bufferLength)), 0));
        }

        ChannelizerFilterRuns.Round round = ChannelizerFilterRuns.receiveRound(channelizer, list);

        //The vector filter runs once the JVM's background warm-up has compiled it: time it from then on
        if(channelizer.getPolyphaseFilter() instanceof HandOffPolyphaseFilter handOff)
        {
            PolyphaseFilterWarmUp warmUp = PolyphaseFilterWarmUp.getInstance();

            if(!warmUp.await(5, TimeUnit.MINUTES))
            {
                throw new IllegalStateException("Vector filter warm-up didn't finish in 5 minutes");
            }

            round.run();
            System.out.println("Warm-up: " + warmUp.getOutcome() + ", " + warmUp.getSummary() + "; using the vector " +
                "filter: " + handOff.isUsingVector());
        }

        long end = System.nanoTime() + mWarmupNanos;

        while(System.nanoTime() < end)
        {
            round.run();
        }

        double[] nanosPerBlock = new double[mRounds];

        for(int x = 0; x < mRounds; x++)
        {
            long blocks = 0;
            long start = System.nanoTime();
            long roundEnd = start + mRoundNanos;
            long now;

            do
            {
                blocks += round.run();
                now = System.nanoTime();
            }
            while(now < roundEnd);

            nanosPerBlock[x] = (now - start) / (double)blocks;
        }

        double bytesPerBlock = Double.NaN;

        if(ChannelizerFilterRuns.isAllocationMeasured())
        {
            double[] bytes = ChannelizerFilterRuns.measureAllocatedBytesPerBlock(round, 0, 3);
            bytesPerBlock = Arrays.stream(bytes).min().orElse(Double.NaN);
        }

        Stats stats = Stats.of(nanosPerBlock);
        String description = PolyphaseFilterFactory.getSelection(selection, PolyphaseFilterFactory::getDefault)
            .implementation() == Implementation.VECTOR_SIMD_PREFERRED ?
            new VectorPolyphaseFilter(new float[2], 2, 1).getDescription() + ", after its warm-up" :
            "Java loop, built into the channelizer";
        System.out.println(String.format(Locale.ROOT, "%s %s %s %.3f %.3f %.3f %.3f %.3f %.4f", RESULT, selection,
            description.replace(' ', '_'), stats.median(), stats.minimum(), stats.maximum(), stats.lowerQuartile(),
            stats.upperQuartile(), bytesPerBlock));
    }

    /**
     * Forks fresh JVMs for the startup measurement and reports the results.
     */
    private void coldStart() throws Exception
    {
        String[] selections = {PolyphaseFilterFactory.SELECTION_JAVA, VECTOR_DIRECT,
            PolyphaseFilterFactory.SELECTION_VECTOR};
        List<List<double[]>> results = List.of(new ArrayList<>(), new ArrayList<>(), new ArrayList<>());
        double quarterMillis = 250.0;

        for(int fork = 0; fork < mForks; fork++)
        {
            for(int x = 0; x < selections.length; x++)
            {
                //Rotate the order each fork
                int index = (x + fork) % selections.length;
                String selection = selections[index];
                //COLD selection q0 ... q15 switchQuarter
                String[] result = fork(COLD_CHILD, COLD, selection, LIVE_SAMPLE_RATE);
                double[] millis = new double[COLD_QUARTERS];
                StringBuilder sb = new StringBuilder();

                for(int q = 0; q < COLD_QUARTERS; q++)
                {
                    millis[q] = Double.parseDouble(result[2 + q]);
                    sb.append(String.format(Locale.ROOT, " %.0f ms (%.0f%%)", millis[q], 100 * millis[q] /
                        quarterMillis));
                }

                results.get(index).add(millis);
                String switched = result[2 + COLD_QUARTERS];
                line(String.format(Locale.ROOT, "  Fork %-13s%s%s", selection + ":", sb,
                    switched.equals("-") ? "" : ", switched to the vector filter in quarter " + switched));
            }
        }

        line("");

        for(int x = 0; x < selections.length; x++)
        {
            List<double[]> forks = results.get(x);
            double[] first = forks.stream().mapToDouble(m -> m[0]).toArray();
            double[] total = forks.stream().mapToDouble(m -> Arrays.stream(m).sum()).toArray();
            line(String.format(Locale.ROOT, "  %-13s first quarter second of data: median %.0f ms (%.0f%% of real " +
                    "time); first 4 seconds of data: median %.0f ms (%.0f%%)", selections[x] + ":",
                Stats.of(first).median(), 100 * Stats.of(first).median() / quarterMillis, Stats.of(total).median(),
                100 * Stats.of(total).median() / (quarterMillis * COLD_QUARTERS)));
        }
    }

    /**
     * Child JVM: times the first quarter seconds of radio data in this fresh JVM, given in real time (it waits for the
     * rest of each quarter second as SDRTrunk waits for the tuner), and prints one COLD line.
     */
    private void coldChild(String selection, double sampleRate) throws Exception
    {
        //Created with the property as given on this JVM's command line, like SDRTrunk
        ComplexPolyphaseChannelizerM2 channelizer = new ComplexPolyphaseChannelizerM2(sampleRate,
            ChannelizerFilterRuns.TAPS_PER_CHANNEL);

        if(selection.equals(VECTOR_DIRECT))
        {
            channelizer.setPolyphaseFilter(new PolyphaseFilterKernel(sampleRate)
                .newFilter(Implementation.VECTOR_SIMD_PREFERRED));
        }

        //A quarter second of data in buffers of 2048 complex samples
        int complexPerQuarter = (int)(sampleRate / 4);
        float[] samples = ChannelizerFilterRuns.getSamples(2 * complexPerQuarter, 2026);
        List<InterleavedComplexSamples> buffers = new ArrayList<>();

        for(int pointer = 0; pointer < samples.length; pointer += 2 * COLD_BUFFER_COMPLEX_SAMPLES)
        {
            buffers.add(new InterleavedComplexSamples(Arrays.copyOfRange(samples, pointer,
                Math.min(samples.length, pointer + 2 * COLD_BUFFER_COMPLEX_SAMPLES)), 0));
        }

        StringBuilder sb = new StringBuilder(COLD + " " + selection);
        String switched = "-";

        long begin = System.nanoTime();

        for(int quarter = 0; quarter < COLD_QUARTERS; quarter++)
        {
            //Real time: the next quarter second of data arrives a quarter second after the last
            long due = begin + quarter * TimeUnit.MILLISECONDS.toNanos(250);

            while(System.nanoTime() < due)
            {
                Thread.sleep(1);
            }

            long start = System.nanoTime();

            for(InterleavedComplexSamples buffer : buffers)
            {
                channelizer.receive(buffer);
            }

            long nanos = System.nanoTime() - start;
            sb.append(String.format(Locale.ROOT, " %.3f", nanos / 1e6));

            if(switched.equals("-") && channelizer.getPolyphaseFilter() instanceof HandOffPolyphaseFilter handOff &&
                handOff.isUsingVector())
            {
                switched = String.valueOf(quarter + 1);
            }
        }

        if(channelizer.getPolyphaseFilter() instanceof HandOffPolyphaseFilter)
        {
            PolyphaseFilterWarmUp warmUp = PolyphaseFilterWarmUp.getInstance();
            System.out.println("Warm-up: " + warmUp.getOutcome() + ", " + warmUp.getSummary());
        }

        System.out.println(sb.append(' ').append(switched));
    }
}
