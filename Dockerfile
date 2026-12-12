FROM python:3.12-slim
COPY requirements.txt /tmp/requirements.txt
COPY wheels/ /wheels/
RUN pip install --no-index --find-links /wheels -r /tmp/requirements.txt
COPY . /app
WORKDIR /app
ENV DB_URL=sqlite:////data/gs.db
EXPOSE 8080
CMD ["python", "-m", "ground_segment.supervisor"]
