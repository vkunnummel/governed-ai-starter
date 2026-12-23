# Choosing an AI destination

Workspace Notes requires **baseline** quality for action items. The starter orders its tiers from lowest to highest as `tiny`, `standard`, `baseline`. A local model defaults to `standard`. Use a higher setting only after evaluating the deployed model for the task.

## Try local inference with cloud disabled

After [local setup](../README.md#persistent-development-setup), use these values in `.env`. Replace existing values for these keys. The included mock returns a fixed response and can simulate baseline routing without a provider key.

```dotenv
AI_SERVICE_URL=http://ai:8003
AI_LOCAL_SERVER_ENABLED=1
AI_LOCAL_SERVER_URL=http://mock-llm:8080
AI_LOCAL_MODEL=demo-model
AI_LOCAL_QUALITY=baseline
AI_EGRESS_PROXY_URL=
AI_NON_REGIONAL_ENABLED=0
AI_NON_REGIONAL_PROXY_URL=
```

Run `docker compose --profile dev-ai up -d --build`. Enable workspace AI and your own consent. Create a private note and click **Suggest action items**. After the first health check, the only destination should be `local_vllm`, labelled **Development mock**. Click **Approve and send**.

Change `AI_LOCAL_QUALITY` to `standard` and recreate the services. Preview now explains that the local tier is insufficient. When an eligible regional route also exists, the preview lists it alongside the local warning. A request specifying `preferred_backend_id` can only use that ID. A failed local request cannot fall back to a cloud provider.

For an actual local model, set the URL to a trusted server on the private inference network. It needs `GET /health` and an OpenAI-compatible `POST /v1/chat/completions`. The operator controls the model classification and network. A URL alone cannot establish that the server runs locally.

## Approve a regional deployment

The built-in regional slot accepts the exact development mock URL or the bundled credential proxy. The real proxy requires an explicit approval even for lower-sensitivity requests. The following example is illustrative. The example host does not serve a model.

```dotenv
REGION=eu_example
AI_SERVICE_URL=http://ai:8003
AI_LOCAL_SERVER_ENABLED=0
AI_LOCAL_SERVER_URL=
AI_EGRESS_PROXY_URL=http://ai-proxy:8080
AI_UPSTREAM_HOST=region.example.org
AI_ALLOWED_UPSTREAM_HOSTS=region.example.org
AI_REGIONAL_MODEL=model-1
AI_REGIONAL_DEPLOYMENT=team-a
AI_REGIONAL_APPROVAL='eu_example|team-a|https://region.example.org:443/v1/chat/completions|model-1'
```

1. Verify the provider account, deployment, hostname and model together. Confirm where prompts, outputs, logs and backups are processed and stored. Check retention, training use, subprocessors, failover regions and deletion terms against your requirements. Keep the provider agreement and evidence of this review with the deployment configuration.
2. Record the approved tuple independently of the live settings. Restrict changes to it. Its fields are the policy region, deployment identifier, full HTTPS endpoint including port, and model, in that order. The deployment identifier documents the approved account binding. The provider must actually route that credential, host and model to that deployment. The starter cannot enforce a provider-specific deployment parameter.
3. Put the key only in `.secrets/ai_provider_key`. Start `docker compose --profile ai up -d --build`. Stop any unneeded mock services. Check that the preview names the expected region, deployment, host and model before using real data.

The app and AI service validate the tuple at startup. The proxy checks it against its configured host, port and path and advertises it on its internal health endpoint. The adapter checks this value again before sending a regional prompt. nginx rejects a different route header and strips it before forwarding. The adapter sets the model in the JSON body. nginx does not parse that body. Keep the AI service and its network trusted.

The app also joins the Compose `edge` network, which permits outbound traffic. Apply network egress controls separately if required. The mock and automated tests establish routing behavior only. Neither a region label nor a passing test establishes actual processing geography or retention.

## What preview checks

The app polls the AI service's [readiness endpoint](operations.md) in the background every five seconds. Health probes contain no user or note data. The service reports healthy adapters with remaining budget and a fingerprint of each route's ID, kind, region, URL, model, quality and approval. A failed check clears the inventory. Results expire after 15 seconds.

Preview itself makes no request to a model. It intersects policy and consent with the recent inventory, matching configuration and required quality. The API returns `allowed_backends`, `destinations` and an optional `routing_warning`. Preview defaults to the highest-ranked eligible route. Changing the selection requires **Review changes**. Execution requires the ID returned in `preferred_backend_id` and the corresponding [single-use reference](../editions/starter/README.md#reviewing-an-ai-request). Execution rechecks eligibility and signs one backend and its destination fingerprint. The service rejects a different configuration before model dispatch. Health can change after a check, so a displayed route can still fail.

Upgrade the app and AI service together. An older service cannot supply the new inventory. If preview reports no matching destination, check the service URL, shared route settings, endpoint health, budget and regional approval. New app instances need a successful readiness poll before they can offer a destination.
