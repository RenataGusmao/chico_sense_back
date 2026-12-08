# Recuperação do MFA e integração com o frontend

Os caminhos abaixo usam o prefixo `/api/v1/auth`. Respostas com códigos, QR Code ou tokens usam `Cache-Control: no-store`. Requisições com corpo usam `Content-Type: application/json`. Os códigos de recuperação são strings de 22 caracteres e distinguem maiúsculas de minúsculas. Os valores abaixo são exemplos esquemáticos.

## Contrato

| Método e caminho | Autorização | Corpo | Resposta |
| --- | --- | --- | --- |
| `POST /login` | Pública | `{"email":"conta@example.com","senha":"<senha>"}` | `200` com `mfa_token`, `token_type`, `expires_in` e `next_step`. |
| `POST /mfa/setup` | Bearer do passo `mfa_setup` ou da recuperação | Sem corpo | `200` com `qr_code` PNG como data URI. |
| `POST /mfa/activate` | Bearer do passo `mfa_setup` ou da recuperação | `{"codigo":"012345"}` | `200` com `access_token`, `token_type`, `expires_in`, `recovery_batch_id` e `recovery_codes`. |
| `POST /mfa/verify` | Bearer do passo `mfa_verify` | `{"codigo":"012345"}` | `200` com `access_token`, `token_type` e `expires_in`. |
| `POST /mfa/recovery` | Bearer do passo `mfa_verify`, obtido com a senha | `{"codigo":"<codigo-de-recuperacao>"}` | `200` com novo `mfa_token`, `token_type`, `expires_in` e `next_step: "mfa_setup"`. |
| `POST /mfa/recovery-codes` | Bearer do passo `mfa_verify`, obtido com a senha | `{"codigo":"012345"}` | `200` com `recovery_batch_id` e `recovery_codes`. O novo lote substitui o anterior e esse TOTP é consumido. |
| `POST /mfa/recovery-codes/ack` | Bearer com o JWT definitivo da própria conta | `{"recovery_batch_id":"<uuid-do-lote>"}` | `204` sem corpo. Repetir a confirmação do mesmo lote é seguro. |

`recovery_batch_id` é um UUID e `recovery_codes` contém dez códigos. A confirmação de armazenamento registra o recebimento. A segurança dos códigos independe da confirmação.

`401` indica credencial, desafio ou código recusado. `409` na ativação indica falta do QR pendente. `409` na confirmação de armazenamento indica lote substituído ou não disponível. `422` indica entrada fora do schema. `429` traz `Retry-After` em segundos. `503` indica indisponibilidade da configuração de autenticação. O formato de erro de negócio continua `{"detail":"<mensagem>"}`.

## Primeira inscrição e exibição

1. Execute `/login`, `/mfa/setup` e `/mfa/activate` como hoje. A ativação retorna uma extensão aditiva do contrato atual com o lote e os códigos.
2. Exiba os códigos uma vez e permita que sejam copiados ou baixados voluntariamente para armazenamento seguro fora da aplicação. Mantenha o lote e os códigos apenas em memória. Remova os códigos ao sair da tela e exclua esses campos de logs, analytics, telemetria e `sessionStorage`.
3. Após o usuário indicar que salvou o lote, chame `/mfa/recovery-codes/ack` com o JWT definitivo e o UUID recebido. Se o retorno da ativação foi perdido, a conta já ativada pode solicitar outro lote usando senha e um TOTP novo em `/mfa/recovery-codes`. Esse caminho também habilita códigos para contas que já tinham MFA antes desta versão.

## Perda do autenticador

1. O usuário autentica a senha em `/login`. Na etapa `mfa_verify`, ofereça a opção de usar um código salvo. Envie o código ao endpoint de recuperação com o `mfa_token` desse passo.
2. No sucesso, descarte o desafio anterior e qualquer JWT mantido localmente. O servidor já revogou as sessões dessa conta, invalidou o autenticador anterior e consumiu o código em uma única transação. Guarde o novo desafio em memória. Ele só autoriza `/mfa/setup` e `/mfa/activate`.
3. Apresente o QR novo e confirme um TOTP do novo autenticador. Guarde o JWT definitivo após essa confirmação e use `/me` para carregar o perfil e os vínculos existentes. Exiba o novo lote e ofereça a confirmação de armazenamento. O novo lote revoga os códigos restantes do anterior.
4. Se o desafio de reinscrição vencer ou a resposta se perder, o usuário pode entrar novamente com senha e usar **outro** código salvo e ainda válido. O código já aceito permanece consumido. Perda simultânea do autenticador e de todos os códigos exige um procedimento institucional aprovado. A mesma exigência vale para ADMIN. O fluxo é de autoatendimento e mantém perfil e vínculos empresariais.

## Alterações na interface existente

- Em `src/modules/auth/authService.js`, faça `confirmarMfa` entregar o JWT e os campos adicionais da resposta de ativação aos seus chamadores. O serviço atual devolve apenas `data.access_token`. Adicione chamadas para recuperação, emissão de lote e confirmação de armazenamento com os bearers descritos na tabela.
- Em `src/modules/auth/pages/useLoginMfa.js`, acrescente o modo de entrada do código salvo ao passo `mfa_verify`. Depois de recuperar, substitua o desafio, limpe QR e código anteriores e use `expires_in` da resposta para o novo prazo. Após ativar, retenha temporariamente o lote para exibir os códigos antes de encerrar o fluxo atual de login. Use o prazo de `Retry-After` já tratado pelo hook em todos os novos passos de autenticação.
- Em `src/shared/services/api.js`, acrescente `/api/v1/auth/mfa/recovery` e `/api/v1/auth/mfa/recovery-codes` à lista `MFA_URLS`, que reserva o bearer temporário e evita que um `401` desses passos apague uma sessão diferente. `/mfa/recovery-codes/ack` usa a sessão definitiva comum.

## Banco, proxy e implantação

- Aplique `20261207_0012_auth_recovery` após `54205b922c9d` no ambiente autorizado. O upgrade acrescenta estado e hashes em `usuarios`, a tabela de orçamento `auth_attempts` e `mfa_recovery_events` com identificador da conta, evento e instante. Sessões MFA anteriores compatíveis começam em versão `0`. A recuperação avança a versão da conta e os tokens antigos deixam de autorizar novas requisições. Um backend anterior desconhece a revogação por versão, portanto planeje recuperação por atualização que preserve essa verificação depois de habilitar o fluxo. O downgrade perde estado de recuperação e revogação.
- Login e recuperação usam três limites simultâneos em janelas fixas de 60 segundos, compartilhadas em PostgreSQL. No login, os limites por origem, conta e par são 60, 18 e 8. Na recuperação são 30, 10 e 5. Tentativas recusadas não prolongam a janela. O contador TOTP permanece separado. O banco usa identificadores HMAC para o orçamento e limpa registros antigos de forma oportunística.
- No Render, configure o comando de início com `--no-proxy-headers` para que `request.client` preserve o par TCP original. Em `AUTH_TRUSTED_PROXY_CIDRS`, informe uma lista JSON com os CIDRs confirmados de todos os saltos de ingresso confiáveis. O aplicativo ignora cabeçalhos vindos de outras origens e percorre a cadeia de `X-Forwarded-For` da direita para a esquerda, parando no primeiro endereço fora das redes confiáveis. Cabeçalhos duplicados, inválidos no trecho relevante ou ausentes para um proxy confiável caem em um orçamento restrito comum. A lista vazia usa apenas o par TCP. Confirme os intervalos e o comportamento do ingresso em homologação antes de usar o limite por cliente no serviço publicado. [Guia do Render sobre proxies confiáveis](https://render.com/articles/how-to-proxy-analytics-through-your-own-domain)
- Publique frontend e backend coordenadamente. O frontend anterior ainda pode concluir a autenticação com os campos existentes, mas descarta os códigos retornados pela ativação. Entregue a tela de exibição junto com esta API. Homologue com a opção de recuperação e com o caminho de emissão de lote para usuários já inscritos.
