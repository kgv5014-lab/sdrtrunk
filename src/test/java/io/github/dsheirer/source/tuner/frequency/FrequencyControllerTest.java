package io.github.dsheirer.source.tuner.frequency;

import io.github.dsheirer.source.SourceException;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.locks.ReentrantLock;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

class FrequencyControllerTest
{
    @Test
    void failedRetuneKeepsControllerAndChannelizerAtLastAcceptedCenter() throws SourceException
    {
        TestTuner tuner = new TestTuner();
        FrequencyController controller = new FrequencyController(tuner);
        controller.setMaximumFrequency(500_000_000L);
        controller.setFrequencyCorrection(5);
        List<Long> centers = new ArrayList<>();
        controller.addSourceEventProcessor(event -> centers.add(event.getValue().longValue()));

        controller.setFrequency(458_700_000L);
        long previousTuned = tuner.getTunedFrequency();
        tuner.fail = true;
        assertThrows(SourceException.class, () -> controller.setFrequency(460_350_000L));
        assertEquals(458_700_000L, controller.getFrequency());
        assertEquals(previousTuned, controller.getTunedFrequency());
        assertEquals(List.of(458_700_000L), centers);

        tuner.fail = false;
        controller.setFrequency(460_350_000L);
        assertEquals(460_350_000L, controller.getFrequency());
        assertEquals(tuner.getTunedFrequency(), controller.getTunedFrequency());
        assertEquals(List.of(458_700_000L, 460_350_000L), centers);
    }

    private static class TestTuner implements FrequencyController.Tunable
    {
        private final ReentrantLock lock = new ReentrantLock();
        private long tuned;
        private boolean fail;

        public ReentrantLock getLock() { return lock; }
        public double getCurrentSampleRate() { return 2_400_000; }
        public boolean canTune(long frequency) { return true; }
        public long getTunedFrequency() { return tuned; }

        public void setTunedFrequency(long frequency) throws SourceException
        {
            if(fail)
            {
                throw new SourceException("rtlsdr_set_center_freq failed (-9)");
            }

            tuned = frequency;
        }
    }
}
