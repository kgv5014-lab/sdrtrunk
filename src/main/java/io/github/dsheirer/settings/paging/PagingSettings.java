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
package io.github.dsheirer.settings.paging;

import io.github.dsheirer.sample.Listener;
import io.github.dsheirer.settings.AbstractSettings;
import io.github.dsheirer.settings.Setting;
import io.github.dsheirer.settings.SettingsType;
import io.github.dsheirer.settings.directory.DirectorySettings;
import java.nio.file.Path;

/**
 * Settings for the two-tone paging decoder: where the station name list lives and whether pages are sent to the call
 * transcriber's log.  Stored in the same place as the earlier PagingPreference, so existing values carry over.
 */
public class PagingSettings extends AbstractSettings
{
    public static final String DEFAULT_TRANSCRIBER_URL = "http://localhost:3000/api/page";
    public static final String DEFAULT_TABLE_FILE_NAME = "paging_tones.csv";
    private final DirectorySettings mDirectorySettings;

    /**
     * Constructs this setting with an update listener
     * @param updateListener to receive notifications whenever these settings change
     * @param directorySettings for the default location of the station name list
     */
    public PagingSettings(Listener<SettingsType> updateListener, DirectorySettings directorySettings)
    {
        super(updateListener);
        mDirectorySettings = directorySettings;
    }

    @Override
    public SettingsType getSettingsType()
    {
        return SettingsType.PAGING;
    }

    /**
     * Default station name list: paging_tones.csv in the SDRTrunk application folder.
     */
    public Path getDefaultTablePath()
    {
        return mDirectorySettings.getDirectoryApplicationRoot().resolve(DEFAULT_TABLE_FILE_NAME);
    }

    /**
     * CSV file that names the station or group for each tone pair.
     */
    public Path getTablePath()
    {
        String path = Setting.PAGING_TABLE_PATH.get(null);
        return path == null || path.isBlank() ? getDefaultTablePath() : Path.of(path);
    }

    public void setTablePath(Path path)
    {
        if(path == null || path.equals(getDefaultTablePath()))
        {
            Setting.PAGING_TABLE_PATH.remove();
        }
        else
        {
            Setting.PAGING_TABLE_PATH.put(path.toString());
        }
        notifySettingsUpdated();
    }

    /**
     * Indicates if decoded pages are posted to the call transcriber's log.  On by default; when the transcriber isn't
     * running the post simply fails and SDRTrunk carries on.
     */
    public boolean isSendToTranscriber()
    {
        return Setting.PAGING_SEND_TO_TRANSCRIBER.getBoolean(true);
    }

    public void setSendToTranscriber(boolean send)
    {
        Setting.PAGING_SEND_TO_TRANSCRIBER.putBoolean(send);
        notifySettingsUpdated();
    }

    /**
     * Address of the transcriber's page endpoint.
     */
    public String getTranscriberUrl()
    {
        return Setting.PAGING_TRANSCRIBER_URL.get(DEFAULT_TRANSCRIBER_URL);
    }

    public void setTranscriberUrl(String url)
    {
        if(url == null || url.isBlank())
        {
            Setting.PAGING_TRANSCRIBER_URL.remove();
        }
        else
        {
            Setting.PAGING_TRANSCRIBER_URL.put(url.strip());
        }
        notifySettingsUpdated();
    }

    /**
     * Transcriber API key.  Only needed when the transcriber runs on a different computer.
     */
    public String getTranscriberApiKey()
    {
        return Setting.PAGING_TRANSCRIBER_API_KEY.get("");
    }

    public void setTranscriberApiKey(String key)
    {
        Setting.PAGING_TRANSCRIBER_API_KEY.put(key == null ? "" : key.strip());
        notifySettingsUpdated();
    }
}
