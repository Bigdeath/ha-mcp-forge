# Local build only. Google Chrome is downloaded from its signed upstream repository.
# Do not publish or redistribute the resulting browser-containing image.
FROM ubuntu:24.04@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09 AS base
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update -o APT::Update::Error-Mode=any && apt-get upgrade -y --with-new-pkgs && rm -rf /var/lib/apt/lists/*
FROM base AS signing
RUN apt-get update -o APT::Update::Error-Mode=any && apt-get install -y --no-install-recommends ca-certificates curl gnupg \
    && curl --fail --location --proto '=https' --tlsv1.2 --max-time 60 https://dl.google.com/linux/linux_signing_key.pub -o /tmp/google.asc \
    && install -d -m 0700 /tmp/forge-gpg \
    && gpg --batch --homedir /tmp/forge-gpg --import /tmp/google.asc \
    && gpg --batch --homedir /tmp/forge-gpg --export EB4C1BFD4F042F6DDDCCEC917721F63BD38B4796 > /tmp/forge-google.gpg \
    && test -s /tmp/forge-google.gpg
FROM base AS pydeps
RUN apt-get update -o APT::Update::Error-Mode=any && apt-get install -y --no-install-recommends python3 python3-venv ca-certificates && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt requirements-renderer.txt ./
RUN python3 -m venv /usr/local/forge-venv \
    && /usr/local/forge-venv/bin/python -m pip install --no-cache-dir --no-deps -r requirements.txt -r requirements-renderer.txt \
    && /usr/local/forge-venv/bin/python -m pip check \
    && /usr/local/forge-venv/bin/python -m pip uninstall -y pip setuptools
FROM base
RUN apt-get update -o APT::Update::Error-Mode=any && apt-get install -y --no-install-recommends ca-certificates
COPY --from=signing /tmp/forge-google.gpg /usr/share/keyrings/forge-google.gpg
RUN printf 'deb [arch=%s signed-by=/usr/share/keyrings/forge-google.gpg] https://dl.google.com/linux/chrome/deb/ stable main\n' "$(dpkg --print-architecture)" > /etc/apt/sources.list.d/forge-google.list \
    && apt-get update -o APT::Update::Error-Mode=any \
    && apt-get install -y --no-install-recommends python3 ca-certificates fonts-liberation fonts-noto-color-emoji google-chrome-stable \
    && dpkg-query -W google-chrome-stable \
    && ln -s /opt/google/chrome/chrome /usr/bin/chromium \
    && rm -rf /var/lib/apt/lists/*
COPY --from=pydeps /usr/local/forge-venv /usr/local/forge-venv
ENV PATH=/usr/local/forge-venv/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
    PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp FORGE_RENDERER_ENABLED=1 FORGE_CHROMIUM_PATH=/usr/bin/chromium
WORKDIR /app
COPY --chmod=0644 host_extension.py dashboard_renderer.py renderer_loopback.py renderer_safety.py ./
COPY --chmod=0644 z2m_logs.py response_paging.py settings.py ./
COPY --chmod=0644 start.py ./
COPY --chmod=0644 LICENSE ./
RUN chmod 0755 /app && chmod 0644 /app/*.py \
    && python -c 'import os,pathlib; os.setgroups([]); os.setgid(65534); os.setuid(65534); files=list(pathlib.Path("/app").glob("*.py")); assert len(files)==8; [p.read_bytes() for p in files]'
RUN chmod 0644 /app/start.py
CMD ["python", "/app/start.py"]
