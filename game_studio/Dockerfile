# One small Python program, standard library only: it takes a page in on standard
# input and serves it on the ingress port to the Supervisor. No port is published.
FROM alpine:3.24
RUN apk add --no-cache python3
COPY server.py /server.py
CMD ["python3", "-u", "/server.py"]
