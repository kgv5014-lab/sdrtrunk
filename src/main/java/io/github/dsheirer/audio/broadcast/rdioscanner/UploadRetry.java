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
import java.time.Duration;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicBoolean;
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

    static final String ID_HEADER = "X-Upload-Id";
    private static final Duration DEADLINE = Duration.ofSeconds(30);

    private UploadRetry()
    {
    }

    /**
     * Each logical upload has one ID across both attempts. Each exchange has its own deadline.
     * Cancelling the result also cancels the active HTTP exchange.
     */
    static CompletableFuture<Outcome> send(HttpClient client, Supplier<HttpClient> freshClient, HttpRequest request)
    {
        HttpRequest first = HttpRequest.newBuilder(request, (name, value) -> true)
            .setHeader(ID_HEADER, UUID.randomUUID().toString())
            .timeout(request.timeout().filter(limit -> limit.compareTo(DEADLINE) < 0).orElse(DEADLINE))
            .build();
        CompletableFuture<Outcome> outcome = new CompletableFuture<>();
        AtomicBoolean answered = new AtomicBoolean();
        exchange(client, first, outcome, answered).whenComplete((response, error) -> {
            if(outcome.isDone() || error == null || answered.get() || !isNoAnswer(error))
            {
                outcome.complete(new Outcome(response, error, null));
                return;
            }

            try
            {
                HttpRequest again = HttpRequest.newBuilder(first, (name, value) -> true)
                    .setHeader(RETRY_HEADER, "1")
                    .build();
                HttpClient fresh = freshClient.get();
                outcome.whenComplete((result, failure) -> fresh.shutdown());
                exchange(fresh, again, outcome, answered).whenComplete((response2, error2) ->
                    outcome.complete(new Outcome(response2, error2, error)));
            }
            catch(RuntimeException e)
            {
                outcome.complete(new Outcome(null, e, error));
            }
        });

        return outcome;
    }

    private static CompletableFuture<HttpResponse<String>> exchange(HttpClient client, HttpRequest request,
        CompletableFuture<Outcome> outcome, AtomicBoolean answered)
    {
        if(outcome.isDone())
        {
            return CompletableFuture.failedFuture(new java.util.concurrent.CancellationException());
        }

        CompletableFuture<HttpResponse<String>> exchange = client.sendAsync(request, info -> {
            answered.set(true);
            return HttpResponse.BodyHandlers.ofString().apply(info);
        });
        outcome.whenComplete((result, failure) -> {
            if(outcome.isCancelled())
            {
                exchange.cancel(true);
            }
        });
        return exchange;
    }

    /** Only retry known stale connection failures before the server sent headers. */
    static boolean isNoAnswer(Throwable error)
    {
        Throwable cause = unwrap(error);
        return cause instanceof IOException &&
            ("HTTP/1.1 header parser received no bytes".equals(cause.getMessage()) ||
                "connection reset".equalsIgnoreCase(cause.getMessage()) ||
                "broken pipe".equalsIgnoreCase(cause.getMessage()));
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
