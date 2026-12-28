FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /opt/site

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
RUN chmod +x manage.py

EXPOSE 6920

CMD ["gunicorn", "--bind", "0.0.0.0:6920", "--workers", "2", "dashboard:app"]
