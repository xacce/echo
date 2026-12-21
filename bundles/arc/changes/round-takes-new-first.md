bump: patch
A dispatch round takes the request numbers given since its last round into the index before it retries slot cleanups and puts lost runs back in the queue, so a new request is checked in the round that first sees it, not one round later.
