FROM python:3.13-slim
WORKDIR /opt/ndc
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app app
COPY seed seed
RUN useradd -u 10001 --create-home ndc && mkdir data && chown ndc data
USER ndc
CMD ["python","-m","uvicorn","app.main:app","--host","0.0.0.0","--port","8080"]
