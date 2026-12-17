# Deploy do backend no Railway

## Serviço novo

1. Crie um serviço PostgreSQL e um serviço conectado ao repositório do backend no mesmo ambiente do Railway.
2. Em **Settings**, selecione a raiz que contém o `Dockerfile`. Em um checkout que inclua o diretório pai, use `/ecommer-loja-de-almofadas-backend`. O Railway detecta o Dockerfile e usa o `CMD` da imagem com a variável `PORT`. [Dockerfiles no Railway](https://docs.railway.com/builds/dockerfiles)
3. Em **Deploy**, configure **Pre-deploy Command** com `alembic upgrade head`, **Healthcheck Path** com `/health` e **Restart Policy** com **On Failure** e até **5** reinícios. [Pré-deploy](https://docs.railway.com/deployments/pre-deploy-command) · [Healthchecks](https://docs.railway.com/deployments/healthchecks) · [Política de reinício](https://docs.railway.com/deployments/restart-policy)
4. Em **Networking**, gere o domínio HTTPS da API em staging ou conecte o domínio de produção. Confirme que `GET /health` retorna `200` após a migração.

## Variáveis do serviço

| Variável | Staging | Produção |
| --- | --- | --- |
| `ENVIRONMENT` | `staging` | `production` |
| `DATABASE_URL` | Referência `${{Postgres.DATABASE_URL}}` do ambiente | Referência `${{Postgres.DATABASE_URL}}` do ambiente |
| `JWT_SECRET_KEY`, `PAYMENT_WEBHOOK_SECRET` | Segredos fortes e distintos, com no mínimo 32 caracteres | Segredos próprios de produção, fortes e distintos, com no mínimo 32 caracteres |
| `CORS_ORIGINS` | Origem HTTPS exata do frontend, como `https://loja-staging.up.railway.app` | Origem HTTPS exata, como `https://loja.exemplo.com.br` |
| `COOKIE_SECURE` | `true` | `true` |
| `COOKIE_SAMESITE` | `none` se a API e o frontend estiverem em sites distintos | `lax` com frontend e API no mesmo site |
| `COOKIE_DOMAIN` | Vazio, restrito ao host da API | Vazio, restrito ao host da API |
| `ENABLE_API_DOCS` | `false` | `false` |
| `STORAGE_BACKEND` | `r2` | `r2` |
| `PAYMENT_PROVIDER`, `INVOICE_PROVIDER` | `mock` para validação sem transações reais | Configure integrações reais antes de abrir o checkout. O adaptador de pagamento disponível neste checkout é mock e o adaptador Bling ainda é um stub. |

Substitua `Postgres` pelo nome do serviço PostgreSQL no Railway. Requisições mutáveis com cookie precisam enviar `Origin` ou `Referer` da origem autorizada. Webhooks sem cookie continuam usando a validação da assinatura.

## Cloudflare R2

1. Crie dois buckets distintos por ambiente. Associe um domínio HTTPS apenas ao bucket do catálogo e preencha `R2_PUBLIC_BUCKET_NAME` e `R2_PUBLIC_BASE_URL`. Deixe o acesso público de desenvolvimento e os domínios públicos desativados no bucket de estampas, NF-e e etiquetas. Preencha `R2_PRIVATE_BUCKET_NAME` com o nome desse bucket. [Buckets públicos no R2](https://developers.cloudflare.com/r2/buckets/public-buckets/)
2. Crie credenciais S3 com leitura e escrita limitadas aos dois buckets do ambiente. Configure `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY` e `R2_ACCOUNT_ID`. Use `R2_ENDPOINT_URL` se houver um endpoint S3 específico. [Credenciais do R2](https://developers.cloudflare.com/r2/api/tokens/)
3. Se já houver objetos em um bucket compartilhado, mantenha-o privado. Copie apenas `catalog/products/` e `collections/` para o bucket público e mantenha as demais chaves no bucket privado. Preserve as chaves e aplique os metadados de cache novos durante a cópia. Faça a troca de configuração após validar os objetos de destino.

O catálogo é servido direto pelo CDN com `public, max-age=3600`. Desativar um item retira a imagem das novas listagens, mas uma URL direta já conhecida continua válida enquanto o objeto existir. Após a exclusão, cópias em cache podem permanecer até o TTL. Mantenha no bucket público apenas imagens aptas à publicação. [Cache e exclusão no R2](https://developers.cloudflare.com/r2/reference/consistency/#caching)
