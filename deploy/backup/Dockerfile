# The same PostgreSQL as the database, plus age (encryption) and rclone (the copy in a second place).
FROM postgres:16-alpine
RUN apk add --no-cache age rclone
COPY omnipost-backup.sh /usr/local/bin/omnipost-backup
RUN chmod 755 /usr/local/bin/omnipost-backup
ENTRYPOINT ["omnipost-backup"]
CMD ["loop"]
