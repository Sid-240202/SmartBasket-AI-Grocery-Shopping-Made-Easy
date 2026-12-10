import os

import uvicorn
from dotenv import load_dotenv

from basket_app.config import ROOT


def main():
    load_dotenv(ROOT.parent / ".env")
    uvicorn.run("basket_app.main:app", host="127.0.0.1", port=int(os.getenv("BASKET_APP_PORT", "8000")))


if __name__ == "__main__":
    main()
