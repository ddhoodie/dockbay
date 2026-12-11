FROM goharbor/prepare:v2.16.0

COPY harbor.yml /input/harbor.yml

RUN sed -i 's|^data_volume:.*|data_volume: /data|' /input/harbor.yml && \
    mkdir -p /config /compose_location /hostfs && \
    ln -s /data /hostfs/data && \
    cat <<'EOF' > /usr/local/bin/harbor-prepare.sh
#!/bin/sh
set -e

for f in \
    /data/secret/registry/root.crt \
    /data/secret/core/private_key.pem \
    /data/secret/keys/secretkey
do
    if [ -d "$f" ]; then
        rmdir "$f"
    fi
done

exec python3 main.py prepare "$@"
EOF
RUN chmod +x /usr/local/bin/harbor-prepare.sh

ENTRYPOINT ["/usr/local/bin/harbor-prepare.sh"]
