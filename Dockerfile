FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml ./
COPY src ./src
RUN pip install --no-cache-dir .
ENV COLLAB_HOST=0.0.0.0 COLLAB_PORT=8080 COLLAB_DB_PATH=/data/collab.db
VOLUME /data
EXPOSE 8080
CMD ["collab-hub"]
