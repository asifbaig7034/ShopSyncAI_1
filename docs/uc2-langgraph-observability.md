# UC-2 owner graph observability

The owner request now runs as a LangGraph graph with named steps for context,
classification, routing, each enabled specialist, owner review, composition,
and persistence. ShopSync saves owner-chat history and auditable decisions in
its own configured MongoDB. With no MongoDB URI, demo storage is disposable.

LangSmith is optional, and no LangSmith account or key is bundled with the
project. To inspect the graph's specialist nodes and timing in LangSmith, add
these lines to the **existing private server-side `.env`**, supplying your own
LangSmith key, then restart FastAPI:

```dotenv
LANGSMITH_TRACING=true
LANGSMITH_API_KEY=your-own-private-key
LANGSMITH_PROJECT=shopsync-uc2
```

Do not put this key in frontend variables, Git, example configs, screenshots,
or chat messages. If the flag or key is absent, owner graph traces are
explicitly disabled even when an unrelated process sets tracing variables.
When enabled, LangSmith traces are only generated for fictional prompts from
the seeded demo owner. Real owner requests and prompts with obvious private
data never activate external tracing. The LangSmith client hides all standard
graph inputs, outputs and metadata (including messages, agent answers, owner
IDs and order details); run structure, node names, status and timing remain
available to troubleshoot.
This means LangSmith cannot display the actual conversation or raw agent
answers. The application-owned owner chat and audit remain available locally.
Only opt in when external telemetry is appropriate for your deployment.

For detailed local state review, use the owner chat history and audit screens.
The LangSmith cloud dashboard requires network access and valid credentials;
no external cloud service is needed for local operation.

Official references:

- [Trace LangGraph agents](https://docs.langchain.com/langsmith/trace-with-langgraph)
- [Prevent logging of sensitive data in traces](https://docs.langchain.com/langsmith/mask-inputs-outputs)
