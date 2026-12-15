FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY lag_monitor.py ./

RUN useradd --system --no-create-home appsvc
USER appsvc

EXPOSE 9308
CMD ["python", "lag_monitor.py"]
