from langchain_groq import ChatGroq
from tavily import TavilyClient
import sys

if not __package__:
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from utils.Config import Config
from RAG.rag_eval_prompt import FACT_CHECK_EXAMPLE, FACT_CHECK_PROMPT

model_name = "llama-3.3-70b-versatile"


groq_api_key = Config.GROQ_API_KEY
client = ChatGroq(api_key=groq_api_key, model=model_name, temperature=0.7, max_tokens=2048)

tavily_api_key = Config.TAVILY_API_KEY
tavily_client = TavilyClient(api_key=tavily_api_key)

def fact_check_claim(claim):
    try:
        print(f"Fact checking claim: {claim}")

        search_result = tavily_client.search(query=claim, search_depth="advanced", max_results=5)

        if not search_result.get("results"):
            return {"claim": claim, "verdict": "No relevant information found to verify the claim", "sources": []}

        evidence = " "
        sources = []


        for result in search_result.get("results", [])[:5]:
            title = result.get('title', 'Unknown Title could not be retrieved')
            content = result.get('content', 'Unknown Content could not be retrieved')
            url = result.get('url', 'Unknown URL could not be retrieved')

            evidence += f"Title: {title}\nContent: {content}\nURL: {url}\n\n"
            sources.append({"title": title, "url": url})


        print("Generating verdict based on the evidence collected...")

        prompt = FACT_CHECK_PROMPT.format(claim=claim, evidence=evidence)
        response = client.invoke(prompt)
        analysis = response.content.strip()

        print("Fact-checking completed.")
        print('=================================')
        print(analysis)
        print('=================================')
        print("Sources:")
        for src in sources:
            print(f"Title: {src['title']}, URL: {src['url']}")

        return {"claim": claim, "verdict": analysis.strip(), "sources": sources}
    except Exception as e:
        print(f"Error during fact-checking: {e}")
        return {"claim": claim, "verdict": "Error during fact-checking.", "sources": []}


if __name__ == "__main__":
    print(fact_check_claim(" ".join(sys.argv[1:]) or FACT_CHECK_EXAMPLE))
