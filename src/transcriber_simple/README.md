# Transcriber Simple - ASR Transcriber with REST API

Automatic Speech Recognition (ASR) transcriber with REST API supporting 

## Features

## Architecture

### Components

The worker application also runs a durable JetStream advisory consumer. When a
job message reaches its delivery limit (including after a worker crash), it
records a service error and removes the exhausted message. Advisory processing
is retried on failure; completed jobs and jobs already in error are not
overwritten. As with other job errors, a later retry can recover the job.
Malformed advisories are logged and acknowledged rather than retried; their
stream sequence is included in the log for investigation. An advisory for an
invalid job message is also acknowledged, but the job message is retained and
the job cannot be marked failed automatically.

The `ADVISORIES` stream retains events for seven days and the `JOBS` stream
retains messages for one day. Run the worker continuously and restore it before
those retention limits expire; an advisory cannot identify a job once its
original message has expired or been deleted.

### Request Flow

## REST API Endpoints


