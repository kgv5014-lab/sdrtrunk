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

package io.github.dsheirer.gui.plus;

import java.awt.EventQueue;
import java.util.function.Supplier;
import javafx.embed.swing.SwingNode;
import javafx.scene.layout.StackPane;
import javax.swing.JComponent;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/**
 * Shows a Swing panel (the SDRTrunk Plus Scanner and Transcripts panels) inside the JavaFX main window.  The panel is
 * created on the Swing event thread the first time the tab is shown.
 */
public class SwingTabContent extends StackPane
{
    private static final Logger mLog = LoggerFactory.getLogger(SwingTabContent.class);
    private final SwingNode mSwingNode = new SwingNode();
    private final Supplier<JComponent> mFactory;
    private boolean mCreated;

    /**
     * Constructs an instance
     * @param factory that creates the Swing panel, called on the Swing event thread
     */
    public SwingTabContent(Supplier<JComponent> factory)
    {
        mFactory = factory;
        getChildren().add(mSwingNode);
    }

    /**
     * Creates the Swing panel, once.  JavaFX thread.
     */
    public void create()
    {
        if(mCreated)
        {
            return;
        }

        mCreated = true;

        EventQueue.invokeLater(() -> {
            try
            {
                mSwingNode.setContent(mFactory.get());
            }
            catch(Throwable t)
            {
                mLog.error("Couldn't create the panel", t);
            }
        });
    }
}
