FROM python:3.11-slim
WORKDIR /app
COPY app/runtime.txt /tmp/runtime.txt
RUN python -m pip install --no-cache-dir -r /tmp/runtime.txt
COPY app/ /app/
COPY drive.py /app/drive.py
ENV PYTHONPATH=/app PYTHONUNBUFFERED=1
