# Use official Python slim image
FROM python:3.10-slim

# Set working directory inside container
WORKDIR /app

# Install system packages needed
RUN apt-get update && \
    apt-get install -y git sqlite3 && \
    rm -rf /var/lib/apt/lists/*

# Copy requirements file and install dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy only necessary project files (skip venv)
COPY src/ src/
COPY templates/ templates/
COPY .env .env

# Set environment variables
ENV FLASK_APP=src/ai_build_predictor/main.py \
    FLASK_RUN_HOST=0.0.0.0 \
    FLASK_RUN_PORT=5090 \
    PYTHONUNBUFFERED=1

# Expose the Flask app port
EXPOSE 5090

# Run the application
CMD ["python", "src/ai_build_predictor/main.py"]
