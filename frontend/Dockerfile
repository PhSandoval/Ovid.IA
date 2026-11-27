FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir streamlit requests python-docx

COPY frontend /app/frontend

RUN useradd --create-home --shell /bin/bash ovidia \
    && chown -R ovidia:ovidia /app

USER ovidia

EXPOSE 8501

CMD ["streamlit", "run", "frontend/app.py", "--server.port=8501", "--server.address=0.0.0.0"]
