# Pinned Blender + ffmpeg so output does not depend on the host distro.
FROM debian:bookworm-slim

ARG BLENDER_VERSION=5.2.5
ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates curl xz-utils ffmpeg python3 python3-venv \
        libx11-6 libxext6 libxi6 libxxf86vm1 libxfixes3 libxrender1 \
        libxkbcommon0 libsm6 libice6 libgl1 libegl1 libglu1-mesa \
        libgomp1 libfontconfig1 libfreetype6 libdbus-1-3 \
    && rm -rf /var/lib/apt/lists/*

RUN curl -fsSL \
        "https://download.blender.org/release/Blender5.2/blender-${BLENDER_VERSION}-linux-x64.tar.xz" \
        -o /tmp/blender.tar.xz \
    && tar -xf /tmp/blender.tar.xz -C /opt \
    && mv "/opt/blender-${BLENDER_VERSION}-linux-x64" /opt/blender \
    && ln -s /opt/blender/blender /usr/local/bin/blender \
    && rm /tmp/blender.tar.xz

ENV C2V_BLENDER=/usr/local/bin/blender

COPY . /app
RUN python3 -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir /app
ENV PATH=/opt/venv/bin:$PATH

WORKDIR /work
ENTRYPOINT ["c2v"]
CMD ["--help"]
