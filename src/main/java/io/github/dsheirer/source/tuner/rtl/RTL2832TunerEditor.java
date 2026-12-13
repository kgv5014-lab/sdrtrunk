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
package io.github.dsheirer.source.tuner.rtl;

import io.github.dsheirer.settings.Settings;
import io.github.dsheirer.source.tuner.TunerType;
import io.github.dsheirer.source.tuner.manager.DiscoveredTuner;
import io.github.dsheirer.source.tuner.manager.TunerManager;
import io.github.dsheirer.source.tuner.rtl.RTL2832TunerController.SampleRate;
import io.github.dsheirer.source.tuner.rtl.e4k.E4KTunerConfiguration;
import io.github.dsheirer.source.tuner.rtl.r8x.R8xTunerConfiguration;
import io.github.dsheirer.source.tuner.ui.TunerEditor;
import io.github.dsheirer.source.tuner.ui.TunerSection;
import io.github.dsheirer.buffer.INativeBuffer;
import io.github.dsheirer.sample.Listener;
import io.github.dsheirer.source.SourceException;
import io.github.dsheirer.source.tuner.channel.TunerChannel;
import io.github.dsheirer.source.tuner.rtl.gain.GainMeasurement;
import io.github.dsheirer.source.tuner.rtl.gain.GainOptimizer;
import io.github.dsheirer.source.tuner.rtl.gain.GainSelector;
import io.github.dsheirer.source.tuner.rtl.gain.GainSweepReport;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.concurrent.atomic.AtomicBoolean;
import javafx.application.Platform;
import javafx.collections.FXCollections;
import javafx.geometry.Insets;
import javafx.scene.control.Alert;
import javafx.scene.control.Button;
import javafx.scene.control.ButtonBar;
import javafx.scene.control.ButtonType;
import javafx.scene.control.ProgressBar;
import javafx.scene.control.TextArea;
import javafx.scene.layout.VBox;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import javafx.scene.control.CheckBox;
import javafx.scene.control.ComboBox;
import javafx.scene.control.Label;
import javafx.scene.control.Tooltip;

/**
 * RTL-2832 tuner editor for all supported embedded tuner types (E4000, FC0012, FC0013, FC2580, R820T and R828D).
 *
 * Gain options are the gains that librtlsdr reports for the embedded tuner, plus the tuner's automatic gain control.
 * The E4000 additionally has a total IF gain that is distributed across its IF gain stages.
 */
public class RTL2832TunerEditor extends TunerEditor<RTL2832Tuner, RTL2832TunerConfiguration>
{
    private static final Logger mLog = LoggerFactory.getLogger(RTL2832TunerEditor.class);
    private ComboBox<SampleRate> mSampleRateCombo;
    private CheckBox mBiasTCheckBox;
    private CheckBox mAgcCheckBox;
    private ComboBox<Gain> mGainCombo;
    private Label mIFGainLabel;
    private ComboBox<Integer> mIFGainCombo;
    private Button mFindGainButton;
    private boolean mFindingGain;

    /**
     * Constructs an instance
     * @param settings for wide-band recordings
     * @param tunerManager for saving configurations
     * @param discoveredTuner to edit
     */
    public RTL2832TunerEditor(Settings settings, TunerManager tunerManager, DiscoveredTuner discoveredTuner)
    {
        super(settings, tunerManager, discoveredTuner);
        init();
        refresh();
    }

    @Override
    public long getMinimumTunableFrequency()
    {
        if(hasTuner() && getTuner().getController().getTunerMinimumFrequency() > 0)
        {
            return getTuner().getController().getTunerMinimumFrequency();
        }

        return R8xTunerConfiguration.MINIMUM_TUNABLE_FREQUENCY_HZ;
    }

    @Override
    public long getMaximumTunableFrequency()
    {
        if(hasTuner() && getTuner().getController().getTunerMaximumFrequency() > 0)
        {
            return getTuner().getController().getTunerMaximumFrequency();
        }

        return R8xTunerConfiguration.MAXIMUM_TUNABLE_FREQUENCY_HZ;
    }

    /**
     * Indicates if the tuner has an E4000 embedded tuner, which supports IF gain control.
     */
    private boolean isE4K()
    {
        return hasTuner() && getTuner().getController().getTunerType() == TunerType.ELONICS_E4000;
    }

    private void init()
    {
        getTuningSection().addRow("Sample Rate", getSampleRateCombo());

        TunerSection gain = addSection("Gain");
        gain.addRow("Gain", getGainCombo(), getAgcCheckBox());
        gain.addRow("", getFindGainButton());
        mIFGainLabel = gain.addRow("IF Gain (dB)", getIFGainCombo());
        addOptimizeGainRow(gain);

        TunerSection options = addSection("Options");
        options.addControl(getBiasTCheckBox());
    }

    @Override
    protected String getTunerInfo()
    {
        StringBuilder sb = new StringBuilder();
        RTL2832TunerController.Descriptor descriptor = getTuner().getController().getDescriptor();
        sb.append("<html><h3>RTL-2832 with ").append(getTuner().getController().getTunerType().getLabel())
                .append(" Tuner</h3>");

        if(descriptor == null)
        {
            sb.append("No EEPROM Descriptor Available");
        }
        else
        {
            sb.append("<b>USB ID: </b>").append(descriptor.getVendorID()).append(":")
                    .append(descriptor.getProductID()).append("<br>");
            sb.append("<b>Vendor: </b>").append(descriptor.getVendorLabel()).append("<br>");
            sb.append("<b>Product: </b>").append(descriptor.getProductLabel()).append("<br>");
            sb.append("<b>Serial: </b>").append(descriptor.getSerial()).append("<br>");
            sb.append("<b>IR Enabled: </b>").append(descriptor.irEnabled()).append("<br>");
            sb.append("<b>Remote Wake: </b>").append(descriptor.remoteWakeupEnabled()).append("<br>");
        }

        return sb.toString();
    }

    @Override
    protected void tunerStatusUpdated()
    {
        getGainCombo().getItems().clear();

        if(hasTuner())
        {
            RTL2832TunerController controller = getTuner().getController();

            if(controller.hasGainControl())
            {
                for(int gain : controller.getTunerGains())
                {
                    getGainCombo().getItems().add(new Gain(gain));
                }
            }
        }

        boolean e4k = isE4K();
        mIFGainLabel.setVisible(e4k);
        getIFGainCombo().setVisible(e4k);

        if(hasTuner() && hasConfiguration())
        {
            RTL2832TunerConfiguration config = getConfiguration();
            RTL2832TunerController controller = getTuner().getController();
            getBiasTCheckBox().setDisable(false);
            getBiasTCheckBox().setSelected(config.isBiasT());
            getSampleRateCombo().setValue(config.getSampleRate());
            //The FC2580 always uses its internal AGC and the FC0012 doesn't support AGC
            boolean agc = controller.hasGainControl() ? controller.hasTunerAGC() && config.isAGC() : true;
            getAgcCheckBox().setDisable(!controller.hasTunerAGC());
            getAgcCheckBox().setSelected(agc);
            getAgcCheckBox().setTooltip(new Tooltip(getAgcToolTip(controller)));
            getGainCombo().setDisable(agc || getGainCombo().getItems().isEmpty());
            getGainCombo().setValue(new Gain(controller.getClosestTunerGain(config.getGain())));
            getFindGainButton().setDisable(!controller.hasGainControl() || mFindingGain);

            if(e4k && config instanceof E4KTunerConfiguration e4kConfig)
            {
                getIFGainCombo().setDisable(false);
                getIFGainCombo().setValue(e4kConfig.getIFGainDb());
            }
        }
        else
        {
            getBiasTCheckBox().setDisable(true);
            getBiasTCheckBox().setSelected(false);
            getAgcCheckBox().setDisable(true);
            getGainCombo().setDisable(true);
            getIFGainCombo().setDisable(true);
            getFindGainButton().setDisable(true);
        }

        updateSampleRateControl();
    }

    @Override
    protected void tunerLockStateUpdated(boolean locked)
    {
        updateSampleRateControl();
    }

    /**
     * Updates the sample rate combo's enabled state and tooltip according to the tuner controller's lock state.
     */
    private void updateSampleRateControl()
    {
        boolean locked = hasTuner() && getTuner().getTunerController().isLockedSampleRate();
        getSampleRateCombo().setDisable(!hasTuner() || !hasConfiguration() || locked);

        if(locked)
        {
            getSampleRateCombo().setTooltip(new Tooltip("Sample rate is locked.  Disable decoding channels to unlock."));
        }
        else if(hasTuner())
        {
            getSampleRateCombo().setTooltip(new Tooltip("Select a sample rate for the tuner"));
        }
        else
        {
            getSampleRateCombo().setTooltip(new Tooltip("No tuner available"));
        }
    }

    private CheckBox getBiasTCheckBox()
    {
        if(mBiasTCheckBox == null)
        {
            mBiasTCheckBox = new CheckBox("Bias-T");
            mBiasTCheckBox.setTooltip(new Tooltip("Provide DC power on the antenna connector (e.g. for an LNA)"));
            mBiasTCheckBox.setDisable(true);
            mBiasTCheckBox.setOnAction(e -> {
                if(!isLoading() && hasTuner())
                {
                    getTuner().getController().setBiasT(mBiasTCheckBox.isSelected());
                    save();
                }
            });
        }

        return mBiasTCheckBox;
    }

    /**
     * Applies the current AGC and gain settings to the tuner and saves the configuration.
     */
    private void applyGain()
    {
        if(isLoading() || !hasTuner())
        {
            return;
        }

        boolean agc = getAgcCheckBox().isSelected();
        Gain gain = getGainCombo().getValue();
        getGainCombo().setDisable(agc || getGainCombo().getItems().isEmpty());

        if(applyToTuner("gain", () -> getTuner().getController().setGain(agc,
                gain != null ? gain.value() : getConfiguration().getGain())))
        {
            save();
        }
    }

    private Button getFindGainButton()
    {
        if(mFindGainButton == null)
        {
            mFindGainButton = new Button("Find Best Gain");
            mFindGainButton.setDisable(true);
            mFindGainButton.setTooltip(new Tooltip("Tries every gain on the frequencies this tuner is listening to " +
                "now and picks the one where signals stand furthest above the noise"));
            mFindGainButton.setOnAction(e -> findBestGain());
        }

        return mFindGainButton;
    }

    /**
     * Sweeps the tuner through its gains in the background and offers the best one.  JavaFX thread.
     */
    private void findBestGain()
    {
        if(!hasTuner() || mFindingGain)
        {
            return;
        }

        final RTL2832Tuner tuner = getTuner();
        final RTL2832TunerController controller = tuner.getController();
        GainOptimizer optimizer = new GainOptimizer(new GainOptimizer.Dongle()
        {
            @Override
            public int[] gains()
            {
                return controller.getTunerGains();
            }

            @Override
            public void setGain(int gain) throws SourceException
            {
                controller.setGain(false, gain);
            }

            @Override
            public long frequency()
            {
                return controller.getFrequency();
            }

            @Override
            public double sampleRate()
            {
                return controller.getSampleRate();
            }

            @Override
            public List<TunerChannel> channels()
            {
                return tuner.getChannelSourceManager() != null ?
                    new ArrayList<>(tuner.getChannelSourceManager().getTunerChannels()) : List.of();
            }

            @Override
            public void addListener(Listener<INativeBuffer> listener)
            {
                controller.addBufferListener(listener);
            }

            @Override
            public void removeListener(Listener<INativeBuffer> listener)
            {
                controller.removeBufferListener(listener);
            }
        });

        Alert confirm = new Alert(Alert.AlertType.CONFIRMATION, "This tries the gain settings on this tuner, on the " +
            "frequencies it is listening to right now, from the lowest up, and stops once it is past the best one.  " +
            "It takes up to " + optimizer.seconds() + " seconds, and calls on this tuner may break up while it " +
            "runs.\n\nFor the best answer, start the channels this tuner is for first.\n\nStart?",
            ButtonType.OK, ButtonType.CANCEL);
        confirm.setTitle("Find Best Gain");
        confirm.setHeaderText(null);
        confirm.initOwner(getWindow());

        if(confirm.showAndWait().orElse(ButtonType.CANCEL) != ButtonType.OK)
        {
            return;
        }

        final int originalGain = controller.getClosestTunerGain(getConfiguration().getGain());
        final int total = controller.getTunerGains().length;
        final AtomicBoolean cancelled = new AtomicBoolean();
        ProgressBar progressBar = new ProgressBar(0);
        progressBar.setPrefWidth(320);
        Label note = new Label(" ");
        VBox content = new VBox(8, progressBar, note);
        content.setPadding(new Insets(10));
        Alert progress = new Alert(Alert.AlertType.NONE, null, ButtonType.CANCEL);
        progress.setTitle("Finding the best gain");
        progress.getDialogPane().setContent(content);
        progress.initOwner(getWindow());
        progress.setOnCloseRequest(e -> cancelled.set(true));
        progress.resultProperty().addListener((observable, oldValue, newValue) -> cancelled.set(true));

        mFindingGain = true;
        getFindGainButton().setDisable(true);
        getGainCombo().setDisable(true);
        getAgcCheckBox().setDisable(true);
        progress.show();

        Thread worker = new Thread(() -> {
            GainOptimizer.Result result = null;
            Throwable error = null;

            try
            {
                result = optimizer.run(originalGain, (done, count, gain) -> Platform.runLater(() -> {
                    progressBar.setProgress(total > 0 ? (double)done / total : 0);
                    note.setText(String.format("Tried %.1f dB (%d of %d)", gain / 10.0, done, count));
                }), cancelled::get);
            }
            catch(Throwable t)
            {
                error = t;
            }

            final GainOptimizer.Result finalResult = result;
            final Throwable finalError = error;

            Platform.runLater(() -> {
                mFindingGain = false;
                cancelled.set(true);
                progress.setOnCloseRequest(null);
                progress.close();

                if(finalError != null)
                {
                    mLog.error("Couldn't find the best gain", finalError);
                    showError("Couldn't find the best gain - " + finalError.getLocalizedMessage());
                }

                //Puts the controls and the tuner back as they were, AGC included
                tunerStatusUpdated();
                applyGain();

                if(finalResult != null && hasTuner() && getTuner() == tuner)
                {
                    offerGain(finalResult, originalGain);
                }
            });
        }, "sdrtrunk-find-best-gain");
        worker.setDaemon(true);
        worker.start();
    }

    /**
     * Shows what the sweep found and applies the chosen gain if the user wants it.  JavaFX thread.
     */
    private void offerGain(GainOptimizer.Result result, int originalGain)
    {
        GainSelector.Choice choice = result.choice();
        mLog.info("Gain sweep chose " + new Gain(choice.gain()) + " by " + choice.rule() + " (was " +
            new Gain(originalGain) + ")");

        for(GainMeasurement m : choice.measurements())
        {
            mLog.info(String.format("Gain sweep %5.1f dB: noise floor %6.1f dB, overload %.3f%%, signal above " +
                "noise %s", m.gain() / 10.0, m.floorDb(), m.clipFraction() * 100,
                Arrays.toString(Arrays.stream(m.snrDb()).mapToObj(v -> String.format("%.1f", v)).toArray())));
        }

        ButtonType use = new ButtonType("Use " + new Gain(choice.gain()), ButtonBar.ButtonData.OK_DONE);
        ButtonType keep = new ButtonType("Keep " + new Gain(originalGain), ButtonBar.ButtonData.CANCEL_CLOSE);
        boolean same = choice.gain() == originalGain && !getAgcCheckBox().isSelected();

        Label header = new Label("Best gain: " + new Gain(choice.gain()) + (choice.gain() == originalGain ?
            " (what it is set to now)" : " (it is set to " + new Gain(originalGain) + ")"));
        header.setStyle("-fx-font-weight: bold;");
        Label reason = new Label(GainSweepReport.reason(result));
        reason.setWrapText(true);
        reason.setMaxWidth(520);
        TextArea table = new TextArea(GainSweepReport.text(result, originalGain));
        table.setEditable(false);
        table.setStyle("-fx-font-family: monospace;");
        table.setPrefRowCount(Math.min(20, choice.measurements().size() + 4));
        table.setPrefColumnCount(70);
        VBox content = new VBox(8, header, reason, table);
        content.setPadding(new Insets(10));

        Alert alert = same ? new Alert(Alert.AlertType.INFORMATION, null, ButtonType.OK) :
            new Alert(Alert.AlertType.INFORMATION, null, use, keep);
        alert.setTitle("Find Best Gain");
        alert.setHeaderText(null);
        alert.getDialogPane().setContent(content);
        alert.initOwner(getWindow());

        if(!same && alert.showAndWait().orElse(keep) == use)
        {
            getAgcCheckBox().setSelected(false);
            getGainCombo().setValue(new Gain(choice.gain()));
            applyGain();
        }
        else if(same)
        {
            alert.showAndWait();
        }
    }

    /**
     * Tool tip for the AGC control that explains when the tuner doesn't support switching AGC.
     */
    private static String getAgcToolTip(RTL2832TunerController controller)
    {
        if(!controller.hasGainControl())
        {
            return "The " + controller.getTunerType().getLabel() + " tuner always uses its automatic gain control (AGC)";
        }
        else if(!controller.hasTunerAGC())
        {
            return "The " + controller.getTunerType().getLabel() + " tuner doesn't support automatic gain control (AGC)";
        }

        return "Turn on the tuner's automatic gain control (AGC)";
    }

    private CheckBox getAgcCheckBox()
    {
        if(mAgcCheckBox == null)
        {
            mAgcCheckBox = new CheckBox("AGC");
            mAgcCheckBox.setDisable(true);
            mAgcCheckBox.setTooltip(new Tooltip("Turn on the tuner's automatic gain control (AGC)"));
            mAgcCheckBox.setOnAction(e -> applyGain());
        }

        return mAgcCheckBox;
    }

    private ComboBox<Gain> getGainCombo()
    {
        if(mGainCombo == null)
        {
            mGainCombo = new ComboBox<>();
            mGainCombo.setMaxWidth(Double.MAX_VALUE);
            mGainCombo.setDisable(true);
            mGainCombo.setTooltip(new Tooltip("Tuner gain.  Turn off AGC to enable adjustment."));
            mGainCombo.setOnAction(e -> applyGain());
        }

        return mGainCombo;
    }

    private ComboBox<Integer> getIFGainCombo()
    {
        if(mIFGainCombo == null)
        {
            mIFGainCombo = new ComboBox<>();
            mIFGainCombo.setMaxWidth(Double.MAX_VALUE);

            for(int gain = RTL2832TunerController.E4K_IF_GAIN_MINIMUM; gain <= RTL2832TunerController.E4K_IF_GAIN_MAXIMUM; gain++)
            {
                mIFGainCombo.getItems().add(gain);
            }

            mIFGainCombo.setDisable(true);
            mIFGainCombo.setTooltip(new Tooltip("E4000 IF gain, distributed across the six IF gain stages"));
            mIFGainCombo.setOnAction(e -> {
                Integer gain = mIFGainCombo.getValue();

                if(!isLoading() && hasTuner() && gain != null &&
                    applyToTuner("IF gain", () -> getTuner().getController().setE4KIFGain(gain)))
                {
                    save();
                }
            });
        }

        return mIFGainCombo;
    }

    private ComboBox<SampleRate> getSampleRateCombo()
    {
        if(mSampleRateCombo == null)
        {
            mSampleRateCombo = new ComboBox<>(FXCollections.observableArrayList(SampleRate.values()));
            mSampleRateCombo.setMaxWidth(Double.MAX_VALUE);
            mSampleRateCombo.setDisable(true);
            mSampleRateCombo.setOnAction(e -> {
                SampleRate sampleRate = mSampleRateCombo.getValue();

                if(!isLoading() && hasTuner() && sampleRate != null &&
                    applyToTuner("sample rate [" + sampleRate.getLabel() + "]",
                        () -> getTuner().getController().setSampleRate(sampleRate)))
                {
                    //Adjust the min/max values for the sample rate.
                    adjustForSampleRate(sampleRate.getRate());
                    save();
                }
            });
        }

        return mSampleRateCombo;
    }

    @Override
    protected void saveOptimizedGain()
    {
        if(hasTuner() && hasConfiguration())
        {
            RTL2832TunerController controller = getTuner().getController();
            getConfiguration().setAGC(controller.isAGC());
            getConfiguration().setGain(controller.getGain());
            saveConfiguration();
        }
    }

    @Override
    public void save()
    {
        if(hasConfiguration() && !isLoading())
        {
            RTL2832TunerConfiguration config = getConfiguration();
            saveCommonSettings(config);
            config.setBiasT(getTuner().getController().isBiasT());
            config.setSampleRate(getSampleRateCombo().getValue());
            config.setAGC(getAgcCheckBox().isSelected());

            if(getGainCombo().getValue() instanceof Gain gain)
            {
                config.setGain(gain.value());
            }

            if(config instanceof E4KTunerConfiguration e4k && getIFGainCombo().getValue() instanceof Integer ifGain)
            {
                e4k.setIFGainDb(ifGain);
            }

            saveConfiguration();
        }
    }

    /**
     * Tuner gain combo box entry.
     * @param value in tenths of a dB
     */
    private record Gain(int value)
    {
        @Override
        public String toString()
        {
            return String.format("%.1f dB", value / 10.0);
        }
    }
}
