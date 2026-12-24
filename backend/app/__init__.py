import logging

# httpx writes the full address of every request at INFO, and calls to Meta carry
# the account's access token in it. Set here so that it holds for the API, the
# workers and any script, whatever they import first.
for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).setLevel(logging.WARNING)
