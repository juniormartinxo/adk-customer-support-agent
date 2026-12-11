// Encaminha o subdomínio próprio para o serviço no Cloud Run.
//
// O mapeamento de domínio do Cloud Run não existe em southamerica-east1, e o
// balanceador de carga do Google tem custo fixo. Este Worker é o caminho sem
// custo: recebe a requisição no domínio próprio e a repete para o endereço
// run.app. Ele não autentica ninguém: a senha continua sendo conferida pelo
// servidor do agente (atendimento/acesso.py), e o cabeçalho Authorization
// passa por aqui sem ser lido nem guardado.
export default {
  async fetch(request, env) {
    const entrada = new URL(request.url);
    const destino = new URL(entrada.pathname + entrada.search, env.ORIGEM);
    const encaminhada = new Request(destino, request);
    encaminhada.headers.set("X-Forwarded-Host", entrada.host);
    // O Cloud Run passa a ver o endereço do Cloudflare, e não o do visitante.
    // Estes dois cabeçalhos levam a informação que se perderia; o servidor os
    // registra ao abrir a página (atendimento/pagina.py).
    encaminhada.headers.set("X-Visitante-IP", request.headers.get("CF-Connecting-IP") ?? "");
    encaminhada.headers.set("X-Visitante-Pais", request.cf?.country ?? "");
    // Sem seguir redirecionamentos: o navegador é quem deve recebê-los.
    return fetch(encaminhada, { redirect: "manual" });
  },
};
