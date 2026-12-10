from langchain_groq import ChatGroq
from tavily import TavilyClient
import json
from Config import Config

model_name = "llama-3.3-70b-versatile"


groq_api_key = Config.GROQ_API_KEY
client = ChatGroq(api_key=groq_api_key, model=model_name, temperature=0.7, max_tokens=2048)

tavily_api_key = Config.TAVILY_API_KEY
tavily_client = TavilyClient(api_key=tavily_api_key)

def fact_check_claim(claim):
    try:
        print(f""" Fact cheching claim: {claim}""")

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

        prompt = f"""
        You are a proffesional fact-checking algorithm. 
        Analyze this claim against the evidence:
        
        CLAIM : {claim}
        EVIDENCE: {evidence}
        Provide a fact-check analysis with:
        1. VERDICT: Choose ONE of these:
              - TRUE: Claim is factually correct based on the evidence.
              - FALSE: Claim is factually incorrect based on the evidence.
              - PARTIALLY TRUE: Claim is partially correct based on the evidence.
              - UNVERIFIABLE: Insufficient evidence to verify the claim.
              - OUTDATED : Claim was true but circumstances have changed.
              
        2. CONFIDENCE : High, Medium, Low
        
        3. EXPLANATION : Briefly explain in 2-3 lines the reasoning behind your verdict.
        
        4. KEY EVIDENCE : Summarize the most relevant pieces of evidence that influenced your verdict.
        
        Keep it concise and factual, do not respond to basic pleasantries. as fact checking is a serious task. only take up questions that you feel are genuine question about fact checking.
        """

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
    
    
fc = fact_check_claim("The Eiffel Tower is located in Berlin.")
print(fc)