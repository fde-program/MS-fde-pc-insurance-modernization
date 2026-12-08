\# FDE Training Notes

\## Week 1 - Day 1: LLM Fundamentals

\### 1. Context Window and Model Capabilities

I learned that LLM can reason over the information provided within its context window. Since the model has no memory between calls, its ability to understand instructions, summarize documents, and answer questions depends on what information is available in the current context window.

\### 2. Diagnosing Model Failures

If an AI assistant starts forgetting earlier instructions in a long conversation, I would first check whether the conversation history has become too long and pushed those instructions out of the context window. To fix this, I would shorten the conversation history, summarize older messages, and make sure the system instructions remain in the context window.

\### 3. Token Budget and Cost Optimization

I would set an appropriate token limit for the model's response based on the task. For example, a short summary does not need a lengthy explanation. Limiting unnecessary output would reduce token costs and response time while still providing the information the client needs.

