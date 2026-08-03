# Refinery Database Assistant Chatbot

An AI-powered SQL database assistant built with **Streamlit**, **LangChain**, **Ollama (`llama3.1`)**, and **Oracle Database (`oracledb`)**.

## Features

- **Natural Language to SQL**: Converts questions about refinery operations (production, employees, purchase orders, suppliers, crude oil stock) into valid Oracle SQL.
- **Query Safety**: Enforces read-only `SELECT` queries to prevent accidental modifications.
- **Automated Error Recovery & Retry**: Attempts self-correction if an SQL error occurs.
- **Natural Language Summaries & Data Tables**: Formats query results into easy-to-read summaries and interactive Streamlit dataframes.

## Project Structure

- `chatbot_db.py` - Main Streamlit application and SQL generation pipeline logic.
- `.env.example` - Template for environment variables.
- `.gitignore` - Excludes sensitive files (`.env`) and Python cache artifacts.

## Setup Instructions

1. **Clone the Repository**:
   ```bash
   git clone <YOUR-REPOSITORY-URL>
   cd week4-db-chatbot
   ```

2. **Set Up Environment Variables**:
   Create a `.env` file in the root directory:
   ```env
   DB_PASSWORD=your_oracle_db_password
   ```

3. **Install Dependencies**:
   ```bash
   pip install streamlit pandas oracledb langchain-ollama python-dotenv
   ```

4. **Ensure Prerequisites**:
   - Oracle Database instance (e.g. running locally on port 1521 with service `XEPDB1`).
   - Ollama with `llama3.1` model pulled: `ollama pull llama3.1`.

5. **Run the Application**:
   ```bash
   streamlit run chatbot_db.py
   ```
