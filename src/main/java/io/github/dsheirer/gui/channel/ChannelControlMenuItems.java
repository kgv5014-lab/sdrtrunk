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

package io.github.dsheirer.gui.channel;

import io.github.dsheirer.controller.channel.Channel;
import io.github.dsheirer.controller.channel.ChannelException;
import io.github.dsheirer.controller.channel.ChannelProcessingManager;
import io.github.dsheirer.util.ThreadPool;
import java.util.ArrayList;
import java.util.List;
import javafx.application.Platform;
import javafx.scene.control.Alert;
import javafx.scene.control.MenuItem;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/**
 * Creates the right-click menu items for controlling a channel (start, stop, restart) so that the
 * Now Playing panel and the spectrum/waterfall display offer the same actions.
 */
public class ChannelControlMenuItems
{
    private static final Logger mLog = LoggerFactory.getLogger(ChannelControlMenuItems.class);

    private ChannelControlMenuItems()
    {
    }

    /**
     * Creates the JavaFX menu items for the channel.  Start is offered when the channel is stopped, Stop and Restart
     * when it is running.  Start, stop and restart run in the background and errors are shown in a dialog.
     *
     * @param channel to control
     * @param manager to start and stop the channel
     * @return menu items in display order
     */
    public static List<MenuItem> create(Channel channel, ChannelProcessingManager manager)
    {
        List<MenuItem> items = new ArrayList<>();
        String title = channel.getShortTitle();

        if(channel.isProcessing())
        {
            MenuItem stop = new MenuItem("Stop: " + title);
            stop.setOnAction(e -> run(channel, manager, true, false));
            items.add(stop);

            MenuItem restart = new MenuItem("Restart: " + title);
            restart.setOnAction(e -> run(channel, manager, true, true));
            items.add(restart);
        }
        else
        {
            MenuItem start = new MenuItem("Start: " + title);
            start.setOnAction(e -> run(channel, manager, false, true));
            items.add(start);
        }


        return items;
    }

    /**
     * Stops and/or starts the channel on a background thread.
     * @param stop true to stop the channel first
     * @param start true to start the channel afterward
     */
    private static void run(Channel channel, ChannelProcessingManager manager, boolean stop,
                            boolean start)
    {
        ThreadPool.CACHED.execute(() -> {
            try
            {
                if(stop && channel.isProcessing())
                {
                    manager.stop(channel);
                }

                if(start && !channel.isProcessing())
                {
                    manager.start(channel);
                }
            }
            catch(ChannelException ce)
            {
                mLog.error("Error " + (start ? "starting" : "stopping") + " channel [" + channel.getName() + "] - " +
                    ce.getMessage());
                Platform.runLater(() -> {
                    Alert alert = new Alert(Alert.AlertType.ERROR, ce.getMessage());
                    alert.setTitle("Channel");
                    alert.setHeaderText("Can't " + (start ? "start" : "stop") + " channel [" + channel.getShortTitle() + "]");
                    alert.show();
                });
            }
        });
    }
}
