// Encaminha o subdomínio próprio para o serviço no Cloud Run.
//
// O mapeamento de domínio do Cloud Run não existe em southamerica-east1, e o
// balanceador de carga do Google tem custo fixo. Este Worker é o caminho sem
// custo: recebe a requisição no domínio próprio e a repete para o endereço
// run.app. Ele não autentica ninguém: a senha continua sendo conferida pelo
// servidor do agente (support_agent/access.py), e o cabeçalho Authorization
// passa por aqui sem ser lido nem guardado.
export default {
  async fetch(request, env) {
    const incoming = new URL(request.url);
    const target = new URL(incoming.pathname + incoming.search, env.ORIGIN);
    const forwarded = new Request(target, request);
    forwarded.headers.set("X-Forwarded-Host", incoming.host);
    // O Cloud Run passa a ver o endereço do Cloudflare, e não o do visitante.
    // Estes dois cabeçalhos levam a informação que se perderia; o servidor os
    // registra ao abrir a página (support_agent/page.py).
    forwarded.headers.set("X-Visitor-IP", request.headers.get("CF-Connecting-IP") ?? "");
    forwarded.headers.set("X-Visitor-Country", request.cf?.country ?? "");
    // Prova ao servidor que a requisição passou por aqui: com PROXY_SECRET
    // definida, ele recusa quem chama o run.app direto, e o X-Visitor-IP acima
    // passa a ser confiável. O segredo fica no Cloudflare
    // (npx wrangler secret put PROXY_SECRET), não neste arquivo. Um valor que
    // o visitante tenha mandado nesse cabeçalho é sempre descartado.
    forwarded.headers.delete("X-Proxy-Secret");
    if (env.PROXY_SECRET) forwarded.headers.set("X-Proxy-Secret", env.PROXY_SECRET);
    // Sem seguir redirecionamentos: o navegador é quem deve recebê-los.
    return fetch(forwarded, { redirect: "manual" });
  },
};
