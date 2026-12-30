"""The upstream side of the benchmark: the same agent, settings and model server as `deepagents run`."""

import os

from deepagents import create_deep_agent
from deepagents.backends import FilesystemBackend
from langchain_openai import ChatOpenAI

model = ChatOpenAI(model="fake", base_url=os.environ["BASE_URL"], api_key="fake", max_retries=0)
agent = create_deep_agent(model=model, backend=FilesystemBackend(root_dir=os.environ["ROOT"], virtual_mode=True))
agent.invoke({"messages": [{"role": "user", "content": "do the task"}]})
