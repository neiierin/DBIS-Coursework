@echo off
chcp 65001 >nul
rem Очищення бази: видаляє всі дизайнери, бренди, колекції й моделі одягу
rem з MongoDB, Elasticsearch, Neo4j і кешу Redis. Схема (шарди, індекси, міграції) лишається.
rem   clear_db.bat        з підтвердженням
rem   clear_db.bat /y     без підтвердження
rem Кластер має бути запущений: docker compose up -d

cd /d "%~dp0"

docker info >nul 2>&1
if errorlevel 1 (
  echo Docker не запущено. Відкрийте Docker Desktop і повторіть.
  exit /b 1
)

if /i not "%~1"=="/y" (
  set /p "ANSWER=Видалити ВСІ дані з бази? Введіть Y для підтвердження: "
)
if /i not "%~1"=="/y" if /i not "%ANSWER%"=="Y" (
  echo Скасовано.
  exit /b 0
)

echo Зупинка генератора й читання...
docker compose stop generator reader

docker compose run --rm tools python -m fashion.main clear
set "CODE=%errorlevel%"

echo Запуск генератора й читання...
docker compose start generator reader

echo.
if "%CODE%"=="0" (echo Базу очищено.) else (echo Помилка під час очищення. Код: %CODE%)
exit /b %CODE%
