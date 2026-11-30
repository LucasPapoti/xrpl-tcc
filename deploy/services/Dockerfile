# Imagem única dos serviços Pistis; o papel vem de PISTIS_ROLE e os segredos do env_file de cada serviço.
# Build a partir da raiz do projeto (o compose.yaml usa context: ../..). Nenhum .env entra na imagem.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app
WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY src/ src/
COPY docs/diagrams/ docs/diagrams/
COPY readme.md ./

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin pistis \
    && mkdir /data && chown pistis /data
USER pistis

# 8080: interface (publicada só em 127.0.0.1 do host); 8090: API entre serviços (só na rede Docker).
EXPOSE 8080 8090
CMD ["python", "-m", "src.pistis.web.app"]
