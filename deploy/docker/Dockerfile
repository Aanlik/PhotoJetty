# Stage 1: Build React frontend
FROM node:22-slim AS web-builder
WORKDIR /src/web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

# Stage 2: Universal runtime (Synology / QNAP / Unraid / Linux)
FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    TZ=Asia/Shanghai \
    PYTHONPATH=/opt/photojetty/engine/src:/opt/photojetty

WORKDIR /opt/photojetty

COPY requirements.txt engine/pyproject.toml ./
RUN python -c "import tomllib, pathlib; deps = tomllib.loads(pathlib.Path('pyproject.toml').read_text())['project']['dependencies']; pathlib.Path('engine-requirements.txt').write_text('\n'.join(deps) + '\n')" \
    && pip install --disable-pip-version-check --no-cache-dir -r requirements.txt -r engine-requirements.txt \
    && rm -f pyproject.toml engine-requirements.txt

COPY LICENSE ./
COPY engine/LICENSE.md ./ENGINE_LICENSE.md
COPY engine/src ./engine/src
COPY app ./app
ARG PHOTOJETTY_VERSION
COPY deploy/build_version.py /tmp/build_version.py
RUN python /tmp/build_version.py app/deployment.py "${PHOTOJETTY_VERSION:-}" && rm /tmp/build_version.py
COPY deploy/docker/entrypoint.py ./entrypoint.py
COPY --from=web-builder /src/web/dist ./public

RUN python -m starters.icloudpd --version \
    && install -d -m 0700 -o 1000 -g 1000 /state /archive /mnt/nas

USER 1000:1000
EXPOSE 8080
CMD ["python", "-B", "/opt/photojetty/entrypoint.py"]
