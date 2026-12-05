# Fantasy Bags — portable container (fallback route for Koyeb/Fly/etc.).
# Python 3.12 stdlib only; no dependencies.
FROM python:3.12-slim
WORKDIR /app
COPY app/ ./app/
ENV PORT=8080
EXPOSE 8080
CMD ["python3", "-m", "app.server"]
