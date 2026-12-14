FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY aws_device_farm_driver ./aws_device_farm_driver

ENV PORT=4020
EXPOSE 4020

CMD ["sh", "-c", "uvicorn aws_device_farm_driver.app:app --host 0.0.0.0 --port ${PORT}"]
