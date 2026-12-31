FROM python:3.12-slim
WORKDIR /app
COPY auth_middleware/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY services/ services/
USER 65532:65532
EXPOSE 8000
CMD ["uvicorn", "services.auth_proxy:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
