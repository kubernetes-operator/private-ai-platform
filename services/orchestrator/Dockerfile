# Offline build: 승인된 내부 base image를 digest로 고정해 전달한다.
#   docker build -f services/orchestrator/Dockerfile --build-arg BASE_IMAGE=<registry>/python:3.14-slim@sha256:... .
# 네트워크 없이 빌드 가능(--network=none 권장): wheelhouse/ + SHA256SUMS + requirements.lock만 사용.
ARG BASE_IMAGE=python:3.14.4-slim-trixie
FROM ${BASE_IMAGE}
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_INPUT=1
WORKDIR /app
COPY requirements.lock /tmp/requirements.lock
COPY wheelhouse /wheelhouse
RUN cd /wheelhouse && sha256sum -c --strict SHA256SUMS \
 && pip install --no-cache-dir --no-index --find-links=/wheelhouse -r /tmp/requirements.lock \
 && cd / && rm -rf /wheelhouse /tmp/requirements.lock \
 && python -m pip uninstall -y pip
COPY services/orchestrator/private_ai /app/private_ai
USER 10001:10001
EXPOSE 8000 8443
CMD ["python","-m","private_ai.serve"]
