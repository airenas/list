# packages/worker

The result worker requires `WORKER_INVNORM_URL`, the full HTTP(S) URL of the
number-normalization endpoint, for example `http://host:3000/invnorm_num`.
The URL must be reachable from the worker (use a container-reachable host when
running Docker). The worker sends `full=1` requests and normalizes both the text
and timestamped lattice, processing each consecutive speaker segment separately.
Original words and their indices are retained: `inv_num_word` holds the
normalized text on the first word of each span and is empty on later words.
Service errors and invalid responses fail the job and follow the normal retry policy.
