# The online version of PatchCrew. Build it inside the app folder:
#   docker build -t patchcrew .
#   docker run --rm -p 8000:8000 patchcrew
#  CI/CD test

FROM node:22-slim AS page
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web ./
RUN npm run build

FROM python:3.11-slim
RUN apt-get update && apt-get install -y --no-install-recommends git ripgrep && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY . ./
COPY --from=page /web/dist ./web/dist
# Projects from strangers are read here, so nothing runs as root
RUN useradd --create-home crew
USER crew
ENV PATCHCREW_ONLINE=1 PYTHONUNBUFFERED=1
EXPOSE 8000
CMD ["python", "server.py"]
