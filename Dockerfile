# Образ застосунку fashion
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LOG_DIR=/app/logs

WORKDIR /app

# Спершу залежності: цей шар кешується, доки не зміниться requirements.txt
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY fashion ./fashion
COPY tests ./tests

# Логи пишуться в /app/logs; docker-compose.yml монтує цей каталог на комп'ютер (./logs)
CMD ["python", "-m", "fashion.tools.docker_demo"]
