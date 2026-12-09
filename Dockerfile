FROM python:3.13-slim

WORKDIR /app

# TZ 환경변수 동작에 필요한 시간대 데이터 + opencv-python-headless가 필요로 하는 라이브러리
RUN apt-get update && apt-get install -y --no-install-recommends tzdata libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY static ./static
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh

ENV LIBRARY_ROOT=/library
ENV STATIC_DIR=/app/static

EXPOSE 8000

# PUID/PGID 환경변수로 비특권 실행을 선택할 수 있다(미지정 시 root + 경고). docker-entrypoint.sh 참고.
ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
