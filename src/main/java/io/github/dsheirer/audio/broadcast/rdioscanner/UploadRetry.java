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

package io.github.dsheirer.audio.broadcast.rdioscanner;

import java.io.IOException;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.net.http.HttpTimeoutException;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CompletionException;
import java.util.concurrent.ExecutionException;
import java.util.function.Supplier;

/**
 * Sends one call upload, and sends it once more on a new connection when the first try failed before any answer
 * came back.
 *
 * Why: Java's HttpClient keeps an idle connection for up to 30 seconds and reuses it for the next upload, while the
 * server may close it sooner (uvicorn's default is 5 seconds). An upload that goes out on such a connection just as
 * the server closes it fails with "HTTP/1.1 header parser received no bytes", and the client does not repeat a POST
 * by itself. The retry uses a client of its own, so it always gets a new connection, and that client is shut down
 * afterwards. It carries the {@link #RETRY_HEADER} header. A real answer from the server (any HTTP status) is never
 * retried, and neither is a timeout.
 */
final class UploadRetry
{
    /**
     * Header that marks the second try, so a server that did get the first one can tell it is the same call (the
     * transcriber then answers it as imported without logging the call twice). Other servers ignore it.
     */
    static final String RETRY_HEADER = "X-Upload-Retry";

    /**
     * How an upload ended.
     *
     * @param response the server's answer, or null when there was none
     * @param error why there was no answer, or null when there was one
     * @param firstError why the first try failed when the upload was sent again, otherwise null
     */
    record Outcome(HttpResponse<String> response, Throwable error, Throwable firstError)
    {
        /**
         * Indicates if the upload was sent a second time
         */
        boolean retried()
        {
            return firstError != null;
        }
    }

    private UploadRetry()
    {
    }

    /**
     * Sends the request with the client and, if it fails before any answer, once more with a new client from
     * freshClient (shut down when that try ends). The returned future always completes normally.
     */
    static CompletableFuture<Outcome> send(HttpClient client, Supplier<HttpClient> freshClient, HttpRequest request)
    {
        CompletableFuture<Outcome> outcome = new CompletableFuture<>();

        client.sendAsync(request, HttpResponse.BodyHandlers.ofString()).whenComplete((response, error) -> {
            if(error == null || !isNoAnswer(error))
            {
                outcome.complete(new Outcome(response, error, null));
                return;
            }

            HttpClient fresh;

            try
            {
                fresh = freshClient.get();
            }
            catch(Throwable t)
            {
                outcome.complete(new Outcome(null, error, null));
                return;
            }

            try
            {
                HttpRequest again = HttpRequest.newBuilder(request, (name, value) -> true)
                    .setHeader(RETRY_HEADER, "1")
                    .build();
                fresh.sendAsync(again, HttpResponse.BodyHandlers.ofString()).whenComplete((response2, error2) -> {
                    fresh.shutdown();
                    outcome.complete(new Outcome(response2, error2, error));
                });
            }
            catch(Throwable t)
            {
                fresh.shutdown();
                outcome.complete(new Outcome(null, t, error));
            }
        });

        return outcome;
    }

    /**
     * Indicates if the failure is a connection that failed or closed before any answer came back: an IOException
     * other than a timeout (a slow server may still be working on the first try).
     */
    static boolean isNoAnswer(Throwable error)
    {
        Throwable cause = unwrap(error);
        return cause instanceof IOException && !(cause instanceof HttpTimeoutException);
    }

    /**
     * The exception inside a CompletionException or ExecutionException
     */
    static Throwable unwrap(Throwable error)
    {
        Throwable cause = error;

        while((cause instanceof CompletionException || cause instanceof ExecutionException) && cause.getCause() != null)
        {
            cause = cause.getCause();
        }

        return cause;
    }
}
