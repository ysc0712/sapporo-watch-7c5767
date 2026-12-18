FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates nodejs npm xvfb xauth fonts-noto-cjk && \
    curl -fsSL https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb -o /tmp/chrome.deb && \
    apt-get install -y /tmp/chrome.deb && rm /tmp/chrome.deb && rm -rf /var/lib/apt/lists/*
WORKDIR /app
RUN pip install --no-cache-dir 'cryptography>=44,<52' 'google-cloud-storage>=3,<4' && \
    npm install --ignore-scripts --no-audit --no-fund playwright-core@1.56.1 robots-parser@3.0.1 && useradd -m watch
COPY cloud.py store.py graph.cjs notify.py kakao.py ./
USER watch
ENTRYPOINT ["xvfb-run","-a","python","-u","cloud.py"]
