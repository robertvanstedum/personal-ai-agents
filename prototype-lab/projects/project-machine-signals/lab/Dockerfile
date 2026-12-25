# The lab's Kafka tools and code in one disposable container, so nothing is installed on the staging host.
FROM python:3.12-slim
ARG KAFKA_VERSION=3.9.1
ARG IAM_AUTH_VERSION=2.3.2
RUN apt-get update && apt-get install -y --no-install-recommends default-jre-headless curl && rm -rf /var/lib/apt/lists/*
RUN curl -fsSL https://archive.apache.org/dist/kafka/${KAFKA_VERSION}/kafka_2.13-${KAFKA_VERSION}.tgz | tar xz -C /opt \
 && mv /opt/kafka_2.13-${KAFKA_VERSION} /opt/kafka \
 && curl -fsSL -o /opt/kafka/libs/aws-msk-iam-auth.jar \
      https://github.com/aws/aws-msk-iam-auth/releases/download/v${IAM_AUTH_VERSION}/aws-msk-iam-auth-${IAM_AUTH_VERSION}-all.jar
WORKDIR /opt/machine-signals
COPY requirements-aws.txt .
RUN pip install --no-cache-dir -r requirements-aws.txt
COPY *.py client.properties ./
ENV KAFKA_AUTH=msk-iam AWS_REGION=us-east-1
CMD ["sleep", "infinity"]
