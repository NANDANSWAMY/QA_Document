# Azure infrastructure

`main.bicep` describes how this system would run on Azure. It is written as code only and has
**not been deployed**. I also couldn't compile it with the Bicep CLI while building it, so run
`az bicep build --file infra/main.bicep` before relying on it.

```bash
az deployment group create -g rg-docqa-dev -f infra/main.bicep \
  -p dbAdminGroupObjectId=<entra-group-id> dbAdminGroupName=<group-name>
```

## Shape

```
          users ──HTTPS──▶ Container App: api (1–5 replicas) ──▶ PostgreSQL (documents, passages, FTS)
                                │                                       ▲
                     upload: blob + message                             │
                                ▼                                       │
             Blob Storage (originals) + Storage Queue (index-jobs) ──▶ Container App: worker (0–4, KEDA)
```

All of it authenticates with one user-assigned managed identity. There are no connection strings,
storage keys or database passwords anywhere.

## Choices and why

| Choice | Why | What I passed on |
|---|---|---|
| **Container Apps** for both the API and the worker | It's the same image the local `docker compose` runs. The worker scales on queue length, down to zero when idle. Revisions and probes come built in. | **App Service** can't scale a background worker on queue depth. **AKS** is too much to run for a small team. **Functions** would split the code into a different programming model. |
| **Storage Queue** for jobs | Its visibility timeout works the same way as the local job lease: if a worker dies, the message comes back and another worker takes it. It's cheap, and KEDA can scale on it. | **Service Bus** adds sessions, topics and dead-lettering that this system doesn't need. It's an easy swap if those become useful. |
| **Blob Storage**, content-addressed | The blob name is the file's SHA-256, the same rule used locally, so re-uploads dedupe for free. Versioning and soft delete protect the originals. | Keeping the files in the database. |
| **PostgreSQL Flexible Server** | Locally, SQLite holds documents, versions, passages and the index, and every swap happens in one transaction. Postgres keeps those same transactional guarantees and adds built-in full-text search (`tsvector`, `ts_rank`), so the keyword retriever carries over as a new `Retriever` class. Login is Entra ID only. | **SQLite on Azure Files**: WAL mode and file locking aren't safe on SMB shares. **Azure AI Search**: it's a good fit if the corpus grows or semantic or vector search is wanted, and it plugs in behind the same `Retriever` interface. I left it out because it costs money even when idle and would be a second source of truth to keep in sync. |
| **Key Vault** | Holds only optional secrets, such as the LLM endpoint key if that answerer is turned on. | — |
| **Log Analytics + Application Insights** | Answer latency, refusal rate and job failures are the numbers that matter here. | — |
| **dev / prod** parameter | Burstable database, LRS storage and one API replica for dev. Zone-redundant HA, ZRS storage and two replicas minimum for prod. | Separate templates per environment. |

## What the code would need to run there

The local build uses SQLite and the local disk. Running on Azure means adding three small classes
behind seams that already exist:

1. A file store that writes blobs (`documents.store_file` / `file_path`).
2. A job source that reads the Storage Queue instead of claiming rows (`worker.claim`). It keeps the
   same idempotent, single-transaction write.
3. A `PostgresFtsRetriever`, registered in `retrieval.RETRIEVERS`.

The support check, answerers, parsing and API don't change.

## Left out on purpose

- **Private networking.** For production, I'd use VNet integration, private endpoints for Storage,
  Postgres and Key Vault, and drop the "allow Azure services" firewall rule. I left it out to keep
  the template readable.
- **Front Door / WAF and custom domain.**
- **Entra ID sign-in for users** (Container Apps built-in auth). The brief scopes accounts to a
  basic login.
- **CI/CD** that builds and pushes the image and runs migrations.
