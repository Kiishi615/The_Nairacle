# Nairacle — Architecture

> AI-powered Nigerian financial research agent. Scrapes and classifies financial news, ingests daily stock prices, and serves a 9-tool reasoning agent via Telegram.

```mermaid
flowchart TD
    USER["👤 Telegram / Web App"]

    subgraph AGENT ["Research Agent — Railway (Always-On)"]
        direction LR
        API["FastAPI Server<br/>Webhook + REST + SSE"]
        CORE["LangChain Agent<br/>Google Gemini ¹"]
        TOOLS["9 Tools:<br/>KB Search · Web Search<br/>Deep Research · Live Prices<br/>Historic Prices · EMA<br/>Ticker Lookup · Opus · Telegram"]
        SESS["Session Manager<br/>SQLite"]
    end

    subgraph INGEST ["Daily News Ingester — GitHub Actions (8 PM WAT)"]
        direction LR
        SCRAPE["Playwright Scraper<br/>4 threads · Firefox"]
        CLASSIFY["Gemini Classifier<br/>keep / discard"]
        EMBED["OpenAI Embeddings<br/>+ Pinecone Upsert"]
    end

    subgraph STOCK ["Stock Price Ingester — GitHub Actions (5 PM WAT, Mon–Fri)"]
        direction LR
        FETCH["TradingView Fetch<br/>~200 stocks + 7 indices"]
        UPSERT["PostgreSQL Upsert<br/>ON CONFLICT UPDATE"]
    end

    PC[("Pinecone<br/>~4,800 article vectors")]
    PG[("PostgreSQL<br/>Daily stock prices")]
    NM["Nairametrics.com"]
    TAVILY["Tavily API"]
    TVIEW["TradingView API"]

    USER <--> API
    API --- SESS
    API --- CORE --- TOOLS

    TOOLS -->|RAG retrieval| PC
    TOOLS -->|Historic prices + EMA| PG
    TOOLS -->|Live prices| TVIEW
    TOOLS -->|Web search + deep research| TAVILY

    NM --> SCRAPE --> CLASSIFY --> EMBED --> PC
    TVIEW --> FETCH --> UPSERT --> PG
```

> ¹ Primary LLM is Google Gemini. Architecture is **model-agnostic** via LangChain's `init_chat_model` — swappable to any provider by changing one config line.
