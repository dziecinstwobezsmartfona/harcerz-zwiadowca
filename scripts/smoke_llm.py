"""This script tests the ability to invoke a model"""

import os

from dotenv import load_dotenv
from langchain.chat_models import init_chat_model

load_dotenv()
LARGE_MODEL = os.getenv("LARGE_MODEL")

model = init_chat_model(LARGE_MODEL)
result = model.invoke("Przywitaj się po polsku w jednym zdaniu")

print(result.content)
