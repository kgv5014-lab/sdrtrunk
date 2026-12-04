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
package io.github.dsheirer.gui.settings.paging;

import io.github.dsheirer.gui.settings.SettingsPage;
import io.github.dsheirer.gui.settings.SettingsPageType;
import io.github.dsheirer.gui.settings.SettingsSection;
import io.github.dsheirer.module.decode.twotone.TwoToneTable;
import io.github.dsheirer.settings.Settings;
import io.github.dsheirer.settings.paging.PagingSettings;
import java.awt.Desktop;
import java.io.File;
import java.nio.file.Path;
import javafx.scene.control.Button;
import javafx.scene.control.TextField;
import javafx.scene.layout.Priority;
import javafx.scene.layout.HBox;
import javafx.stage.FileChooser;
import org.controlsfx.control.ToggleSwitch;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/**
 * Settings page for the two-tone paging decoder (SDRTrunk Plus).
 */
public class PagingSettingsPage extends SettingsPage
{
    private final static Logger mLog = LoggerFactory.getLogger(PagingSettingsPage.class);
    private final PagingSettings mPagingSettings;
    private final TextField mTablePathField = new TextField();
    private final TextField mUrlField = new TextField();
    private final TextField mApiKeyField = new TextField();
    private final ToggleSwitch mSendSwitch = new ToggleSwitch();

    public PagingSettingsPage(Settings settings)
    {
        super(SettingsPageType.TWO_TONE_PAGING, settings);
        mPagingSettings = settings.getPagingSettings();

        SettingsSection list = addSection("Station List");
        list.addHelp("Turn on the Two-Tone Paging decoder in each NBFM channel's Auxiliary Decoders.  The station " +
            "list names the station or group for each pair of tones.  Pages that aren't on the list show their " +
            "measured tones in the Events tab so you can add them.");
        mTablePathField.setText(mPagingSettings.getTablePath().toString());
        mTablePathField.setEditable(false);
        mTablePathField.setPrefColumnCount(30);
        HBox.setHgrow(mTablePathField, Priority.ALWAYS);
        Button openButton = new Button("Open");
        openButton.setOnAction(event -> openTable());
        Button changeButton = new Button("Change...");
        changeButton.setOnAction(event -> changeTable());
        Button defaultButton = new Button("Default");
        defaultButton.setOnAction(event -> {
            mPagingSettings.setTablePath(null);
            mTablePathField.setText(mPagingSettings.getTablePath().toString());
        });
        list.addRow("Station list file", mTablePathField, openButton, changeButton, defaultButton);

        SettingsSection transcriber = addSection("Call Transcriber");
        mSendSwitch.setSelected(mPagingSettings.isSendToTranscriber());
        mSendSwitch.selectedProperty().addListener((observable, oldValue, selected) -> {
            mPagingSettings.setSendToTranscriber(selected);
            updateEnabled();
        });
        transcriber.addRow("Send pages to the call transcriber log", mSendSwitch);

        mUrlField.setText(mPagingSettings.getTranscriberUrl());
        mUrlField.setPromptText(PagingSettings.DEFAULT_TRANSCRIBER_URL);
        mUrlField.setPrefColumnCount(30);
        mUrlField.setOnAction(event -> saveUrl());
        mUrlField.focusedProperty().addListener((observable, wasFocused, focused) -> {
            if(!focused)
            {
                saveUrl();
            }
        });
        transcriber.addRow("Transcriber address", mUrlField)
            .help("Also used for the aviation mute switch and Smart Fire Scan.");

        mApiKeyField.setText(mPagingSettings.getTranscriberApiKey());
        mApiKeyField.setPromptText("Only needed when the transcriber runs on another computer");
        mApiKeyField.setPrefColumnCount(30);
        mApiKeyField.setOnAction(event -> mPagingSettings.setTranscriberApiKey(mApiKeyField.getText()));
        mApiKeyField.focusedProperty().addListener((observable, wasFocused, focused) -> {
            if(!focused)
            {
                mPagingSettings.setTranscriberApiKey(mApiKeyField.getText());
            }
        });
        transcriber.addRow("Transcriber API key", mApiKeyField);
        updateEnabled();
    }

    private void saveUrl()
    {
        mPagingSettings.setTranscriberUrl(mUrlField.getText());
        mUrlField.setText(mPagingSettings.getTranscriberUrl());
    }

    private void updateEnabled()
    {
        mUrlField.setDisable(!mSendSwitch.isSelected());
        mApiKeyField.setDisable(!mSendSwitch.isSelected());
    }

    /**
     * Opens the station list in the computer's default editor for CSV files, creating it first if needed.
     */
    private void openTable()
    {
        Path path = mPagingSettings.getTablePath();
        TwoToneTable.createIfMissing(path);

        Thread thread = new Thread(() -> {
            try
            {
                Desktop.getDesktop().open(path.toFile());
            }
            catch(Exception e)
            {
                mLog.error("Couldn't open two-tone station list " + path, e);
            }
        }, "open two-tone station list");
        thread.setDaemon(true);
        thread.start();
    }

    private void changeTable()
    {
        FileChooser chooser = new FileChooser();
        chooser.setTitle("Two-Tone Station List");
        chooser.getExtensionFilters().add(new FileChooser.ExtensionFilter("CSV files", "*.csv"));
        File current = mPagingSettings.getTablePath().toFile();

        if(current.getParentFile() != null && current.getParentFile().isDirectory())
        {
            chooser.setInitialDirectory(current.getParentFile());
        }

        chooser.setInitialFileName(current.getName());
        File selected = chooser.showSaveDialog(getScene() != null ? getScene().getWindow() : null);

        if(selected != null)
        {
            mPagingSettings.setTablePath(selected.toPath());
            mTablePathField.setText(mPagingSettings.getTablePath().toString());
        }
    }
}
