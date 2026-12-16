@echo off
chcp 65001 >nul
rem Запуск усіх автотестів (pytest) у Docker.
rem   run_tests.bat                      усі 9 файлів тестів
rem   run_tests.bat tests\test_cache.py  один файл
rem   run_tests.bat -k lemma             тести за назвою
rem Кластер має бути запущений: docker compose up -d

cd /d "%~dp0"

docker info >nul 2>&1
if errorlevel 1 (
  echo Docker не запущено. Відкрийте Docker Desktop і повторіть.
  exit /b 1
)

echo Збирання образу застосунку...
docker compose build tests
if errorlevel 1 exit /b 1

set "ARGS=%*"
if not defined ARGS set "ARGS=tests"
set "ARGS=%ARGS:\=/%"

docker compose run --rm tests python -m pytest -v %ARGS%
set "CODE=%errorlevel%"

echo.
if "%CODE%"=="0" (echo Усі тести пройдено.) else (echo Є тести, що не пройшли. Код: %CODE%)
exit /b %CODE%
