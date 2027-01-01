FROM ubuntu:24.04
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    build-essential cmake libssl-dev ca-certificates python3 iproute2 util-linux \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /artifact
COPY . .
RUN useradd -u 10001 -d /artifact -M runner && chown -R runner /artifact
USER runner
RUN make test
CMD ["python3", "scripts/demo.py"]
