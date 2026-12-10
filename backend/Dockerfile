FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt
COPY . /app/backend
ENV PYTHONPATH=/app/backend
ENV LAB_FRONTEND=/app/frontend
ENV SPARSEMAP_DATA=/data
ENV SPARSEMAP_PORT=15100
EXPOSE 15100
CMD ["python", "-m", "main"]
