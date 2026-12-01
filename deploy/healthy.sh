#!/bin/sh
# Does the running app answer its sign-in page?
for _ in 1 2 3 4 5 6 7 8 9 10; do
    sleep 2
    curl -fsS -m 10 -o /dev/null --unix-socket /run/slowtide/web.sock -H 'X-Forwarded-Proto: https' \
        http://127.0.0.1/login/ && exit 0
done
exit 1
