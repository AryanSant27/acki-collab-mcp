FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml ./
COPY src ./src
RUN pip install --no-cache-dir --default-timeout=120 --retries=8 .
ENV COLLAB_HOST=0.0.0.0 COLLAB_PORT=8080 COLLAB_DB_PATH=/data/collab.db
RUN useradd --create-home --uid 10001 hub && mkdir /data && chown hub /data
VOLUME /data
USER hub
EXPOSE 8080
CMD ["collab-hub"]
