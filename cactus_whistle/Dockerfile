FROM python:3.13-slim-bookworm AS assets
WORKDIR /build
COPY download_assets.py .
RUN python download_assets.py /assets

FROM python:3.13-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    CACTUS_TELEMETRY=0 DO_NOT_TRACK=1 HF_HUB_OFFLINE=1 \
    HF_HUB_DISABLE_TELEMETRY=1 TRANSFORMERS_OFFLINE=1 \
    WHISTLE_MODEL=/opt/whistle/assets/whistle.cact \
    CACTUS_LIB_PATH=/opt/whistle/assets/libcactus.so
RUN apt-get update && apt-get install --no-install-recommends -y \
    libseccomp2 libstdc++6 libgomp1 tini util-linux \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY --from=assets /assets /opt/whistle/assets
COPY whistle_server /app/whistle_server
COPY run.sh /usr/local/bin/run-whistle
RUN chmod 0555 /usr/local/bin/run-whistle \
    && chmod -R a-w /opt/whistle/assets \
    && mkdir -p /tmp/whistle \
    && chown 10001:10001 /tmp/whistle
EXPOSE 10301
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["/usr/local/bin/run-whistle"]
