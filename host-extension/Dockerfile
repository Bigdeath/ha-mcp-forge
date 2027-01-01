FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
WORKDIR /app
RUN apt-get update && apt-get upgrade -y --with-new-pkgs --no-install-recommends && rm -rf /var/lib/apt/lists/*
COPY host-extension/requirements.txt ./requirements.txt
RUN python -m pip install --no-cache-dir --no-deps -r requirements.txt && python -m pip check && python -m pip uninstall -y pip setuptools \
    && python -c 'import pathlib, shutil, sysconfig; shutil.rmtree(pathlib.Path(sysconfig.get_path("stdlib")) / "ensurepip")'

COPY host-extension/host_extension.py ./
COPY api/z2m_logs.py api/response_paging.py api/settings.py ./
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 65534:65534
CMD ["uvicorn","host_extension:app","--host","0.0.0.0","--port","8486","--no-access-log"]
