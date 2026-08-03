import os
os.environ["KMP_DUPLICATE_LIB_OK"] = "TRUE"
import re
import pandas as pd
import streamlit as st
import oracledb
from langchain_ollama import ChatOllama
from dotenv import load_dotenv

load_dotenv()

st.title("Refinery Database Assistant")

# temperature=0 makes the model's output more consistent/deterministic —
# less likely to reinvent a new mistake each run
llm = ChatOllama(model="llama3.1", temperature=0)

# ---------------------------------------------------------------------------
# SCHEMA — what tables exist, and exactly how they're allowed to connect.
# Being explicit about relationships stops the AI from guessing wrong joins.
# ---------------------------------------------------------------------------
SCHEMA_INFO = """
Tables and columns:
- departments(department_id, department_name)
- employees(employee_id, first_name, last_name, salary, department_id, hire_date)
- products(product_id, product_name) -- includes 'Crude Oil', 'Diesel', 'Petrol', 'Kerosene', 'LPG'
- production(production_id, product_id, quantity, production_date) -- one row per product per day; quantity is the amount produced that day
- suppliers(supplier_id, supplier_name)
- purchase_orders(order_id, supplier_id, product_id, amount, order_date, status) -- status is EXACTLY one of: 'Pending', 'Completed', 'Cancelled' (case-sensitive, use these exact strings in WHERE clauses)
- crude_stock(stock_id, stock_date, quantity) -- daily INVENTORY snapshot only, NOT linked to any other table

VALID RELATIONSHIPS (only ever JOIN on these exact pairs, never guess a different one):
- employees.department_id = departments.department_id
- production.product_id = products.product_id
- purchase_orders.product_id = products.product_id
- purchase_orders.supplier_id = suppliers.supplier_id
- crude_stock has NO relationship to any other table. Never JOIN it to anything.

DATABASE DIALECT: This is Oracle SQL. Follow these rules strictly:
- Do NOT use LIMIT. To get the top N rows, use: ORDER BY <col> DESC FETCH FIRST 1 ROWS ONLY
- Do NOT alias tables with AS (e.g. write "employees e" not "employees AS e")
- Date literals must use DATE 'YYYY-MM-DD' format

QUERY PATTERNS FOR COMMON QUESTION TYPES:
- "total production" of a product means SUM(quantity) from the production table, grouped by product_id, joined to products for the name.
- "highest total X" / "most X" means: aggregate (SUM or COUNT as appropriate), GROUP BY the entity, ORDER BY the aggregate DESC, FETCH FIRST 1 ROWS ONLY.
- "lowest total X" means the same aggregation but ORDER BY ASC FETCH FIRST 1 ROWS ONLY.
- "completed orders" always means purchase_orders WHERE status = 'Completed'.
- "number of orders" means COUNT(order_id) (or COUNT(*)), not SUM(amount).
- "appears in the most purchase orders" for a product means COUNT(order_id) from purchase_orders grouped by product_id — this does NOT require joining production at all.
- When a question asks "which X has the highest/lowest Y", always return both the name (via JOIN) and the aggregated value in the SELECT list, not just the aggregate.

EXAMPLES:
Q: Which product has the highest total production?
A: SELECT p.product_name, SUM(pr.quantity) AS total_qty
   FROM production pr JOIN products p ON pr.product_id = p.product_id
   GROUP BY p.product_name
   ORDER BY total_qty DESC
   FETCH FIRST 1 ROWS ONLY

Q: Which supplier has the highest number of completed orders?
A: SELECT s.supplier_name, COUNT(po.order_id) AS completed_count
   FROM purchase_orders po JOIN suppliers s ON po.supplier_id = s.supplier_id
   WHERE po.status = 'Completed'
   GROUP BY s.supplier_name
   ORDER BY completed_count DESC
   FETCH FIRST 1 ROWS ONLY
"""

# ---------------------------------------------------------------------------
# ORACLE-SPECIFIC RULES — every real dialect mistake seen so far, fixed once.
# ---------------------------------------------------------------------------
ORACLE_RULES = """
Important Oracle SQL rules:
- Do NOT use AS for table aliases (write "FROM t T1", NOT "FROM t AS T1"). AS is fine for column aliases.
- Do not add a trailing semicolon.
- Do NOT limit rows unless asked. Oracle uses FETCH FIRST n ROWS ONLY, never LIMIT.
- Use Oracle DATE literals: DATE '2021-12-31', never a plain string.
- Use SYSDATE for "today" and relative dates.
- Subtracting two DATE columns (date1 - date2) already returns a plain NUMBER of days.
  Never wrap it in EXTRACT() or TO_NUMBER() — just compare it directly.
- Only JOIN tables using the exact relationships listed in the schema. Never invent a join.
- NEVER join a table to itself unless explicitly asked to compare rows within the same table.
- Only ever write a SELECT statement. Never INSERT, UPDATE, DELETE, DROP, ALTER, or CREATE.

EXAMPLE — relative date range questions:
Question: "Show orders placed between 30 and 90 days ago"
Correct SQL: SELECT * FROM purchase_orders WHERE order_date BETWEEN SYSDATE - 90 AND SYSDATE - 30

Question: "What was produced in the last 30 days?"
Correct SQL: SELECT * FROM production WHERE production_date >= SYSDATE - 30

Question: "Which department has the highest average salary?"
Correct SQL: SELECT D.department_name FROM departments D JOIN employees E ON D.department_id = E.department_id GROUP BY D.department_id, D.department_name ORDER BY AVG(E.salary) DESC FETCH FIRST 1 ROW ONLY;

Follow this exact pattern for relative dates: SYSDATE - <number>, compared directly,
no self-joins, no INTERVAL keyword, no hardcoded years.
"""

def get_db_connection():
    return oracledb.connect(
        user="system",
        password=os.environ.get("DB_PASSWORD"),
        dsn="localhost:1521/XEPDB1"
    )

# ---------------------------------------------------------------------------
# STEP 0: Is this even a database question?
# Fixes the "hi" problem — small talk never reaches SQL generation at all.
# ---------------------------------------------------------------------------
GREETINGS = {"hi", "hello", "hey", "hii", "hiii", "yo", "sup", "thanks", "thank you", "bye", "goodbye"}

def is_database_question(question):
    q = question.strip().lower().rstrip("!?.")
    if q in GREETINGS:
        return False

    classify_prompt = f"""Answer with exactly one word: DATABASE or CHAT.
Does this message require querying a refinery database (production, purchase orders,
employees, salaries, suppliers, or crude oil stock), or is it just a greeting or general chat?

Message: "{question}"

Answer with exactly one word: DATABASE or CHAT."""
    response = llm.invoke(classify_prompt).content.strip().upper()
    return response.startswith("DATABASE")

# ---------------------------------------------------------------------------
# SQL generation, cleanup, and a safety check before anything ever runs
# ---------------------------------------------------------------------------
def clean_sql(sql_query):
    sql_query = sql_query.strip()
    if sql_query.startswith("```"):
        sql_query = sql_query.split("```")[1]
        if sql_query.lower().startswith("sql"):
            sql_query = sql_query[3:]
        sql_query = sql_query.strip()
    sql_query = sql_query.rstrip(";").strip()
    sql_query = re.sub(r'\b(FROM|JOIN)\s+(\w+)\s+AS\s+(\w+)', r'\1 \2 \3', sql_query, flags=re.IGNORECASE)
    return sql_query

def is_safe_select(sql_query):
    """Only ever allow read-only SELECT statements."""
    q = sql_query.strip().upper()
    if not q.startswith("SELECT"):
        return False
    forbidden = ["INSERT ", "UPDATE ", "DELETE ", "DROP ", "ALTER ", "TRUNCATE ", "MERGE ", "CREATE "]
    return not any(word in q for word in forbidden)

def generate_sql(question, previous_sql=None, previous_error=None):
    retry_note = ""
    if previous_error:
        retry_note = f"""
Your previous attempt failed. Fix it — do not repeat the same mistake.
Previous SQL: {previous_sql}
Database error: {previous_error}
"""
    sql_prompt = f"""You are an Oracle SQL expert. Given this schema:
{SCHEMA_INFO}

{ORACLE_RULES}
{retry_note}
Write ONE Oracle SQL query to answer this question:
{question}

Only output the SQL query, nothing else. Do not use markdown code blocks."""

    sql_response = llm.invoke(sql_prompt)
    return clean_sql(sql_response.content)

def run_sql(sql_query):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute(sql_query)
    columns = [col[0] for col in cursor.description]
    rows = cursor.fetchall()
    cursor.close()
    conn.close()
    return columns, rows

def ask_database_with_retry(question, max_attempts=3):
    sql_query = generate_sql(question)
    last_error = None

    for attempt in range(1, max_attempts + 1):
        if not is_safe_select(sql_query):
            last_error = "Generated statement was not a safe read-only SELECT query."
        else:
            try:
                columns, rows = run_sql(sql_query)
                return sql_query, columns, rows, attempt, None
            except Exception as e:
                last_error = str(e)

        if attempt < max_attempts:
            sql_query = generate_sql(question, previous_sql=sql_query, previous_error=last_error)

    return sql_query, None, None, max_attempts, last_error

def summarize(question, sql_query, columns, rows):
    if len(rows) == 0:
        return "No matching records were found for that question."

    summary_prompt = f"""The user asked: {question}
The SQL query returned {len(rows)} row(s) with columns: {columns}
Sample of results (up to 5 rows): {rows[:5]}

Write a short, plain-English answer.
- Always state the total number of results clearly.
- Do NOT try to list every row.
- Mention the full list is shown in the table below."""
    return llm.invoke(summary_prompt).content

# ---------------------------------------------------------------------------
# UI
# ---------------------------------------------------------------------------
question = st.chat_input("Ask about the refinery database...")

if question:
    st.chat_message("user").write(question)

    if not is_database_question(question):
        chat_prompt = f"""You are a friendly assistant for a refinery database chatbot.
Reply briefly and naturally, and remind the user you can answer questions about
production, purchase orders, employees, suppliers, or crude oil stock.

Message: {question}"""
        st.chat_message("assistant").write(llm.invoke(chat_prompt).content)

    else:
        with st.spinner("Working on it..."):
            sql_query, columns, rows, attempts, error = ask_database_with_retry(question)

        with st.expander(f"See the SQL query used (attempt {attempts})", expanded=True):
            st.code(sql_query, language="sql")

        if error:
            st.chat_message("assistant").write(
                f"I tried {attempts} times but couldn't write valid SQL for that question."
            )
            st.error(error)
        else:
            answer = summarize(question, sql_query, columns, rows)
            st.chat_message("assistant").write(answer)
            if rows:
                df = pd.DataFrame(rows, columns=columns)
                df.index = df.index + 1
                st.dataframe(df, use_container_width=True)