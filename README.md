# Integração Intelbras AMT para Home Assistant

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://github.com/hacs/integration)
[![GitHub Release](https://img.shields.io/github/v/release/robsonfelix/intelbras-amt-hass-integration?include_prereleases)](https://github.com/robsonfelix/intelbras-amt-hass-integration/releases)
[![License](https://img.shields.io/github/license/robsonfelix/intelbras-amt-hass-integration)](LICENSE)

Integração nativa para Home Assistant dos sistemas de alarme Intelbras AMT 4010, AMT 2018 e AMT 1016.

## Adicionar ao Home Assistant

[![Abrir sua instância do Home Assistant e adicionar este repositório ao HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=robsonfelix&repository=intelbras-amt-hass-integration&category=integration)

## Funcionalidades

- **Painéis de Alarme**: Central e partições com código de segurança obrigatório
- **Modo Stay**: Armar em modo stay (parcial)
- **Monitoramento de Zonas**: Até 64 zonas com status aberta, violada, anulada, tamper e curto-circuito
- **Controle de Partições**: Painéis individuais para armar/desarmar partições A, B, C, D (com código)
- **Controle de PGM**: 19 saídas PGM (switches on/off)
- **Controle da Sirene**: Switch para ligar/desligar sirene
- **Sensores de Status**: Nível da bateria, energia AC, problemas detalhados
- **Contadores de Zonas**: Quantidade de zonas abertas, violadas e anuladas

## Arquitetura: Modo Servidor

Esta integração funciona em **modo servidor**: o Home Assistant abre uma porta TCP e aguarda a conexão da central AMT. A central é configurada para conectar ao IP do Home Assistant.

```
┌─────────────────┐         ┌─────────────────┐
│   Central AMT   │ ──────► │  Home Assistant │
│  (IP da rede)   │  TCP    │   (porta 9009)  │
└─────────────────┘         └─────────────────┘
```

**Vantagens:**
- Conexão mais estável (central mantém a conexão ativa)
- Não requer configuração de NAT/firewall na direção HA→Central
- Compatível com protocolo ISECNet/ISECMobile

## Modo Proxy: manter o app Intelbras

Use este modo se a central não tem um destino livre. A central conecta no Home Assistant, que repassa tudo ao servidor original e lê o estado no caminho:

```
Central AMT ──► Home Assistant (9009) ──► servidor Intelbras (amt.intelbras.com.br:9009)
     └────────► empresa de segurança (não muda)
```

> **Atenção**: altere somente o destino do acesso Intelbras. Nunca aponte o destino da empresa de segurança para o Home Assistant.

### Configuração

1. Anote o que está programado hoje nos dois destinos da central (endereço, porta, e se usa IP ou DNS) e descubra qual é o da Intelbras.
2. Dê um IP fixo ao Home Assistant e à central.
3. No Home Assistant, adicione a integração, escolha **Proxy** e informe a senha de usuário da central, o servidor e a porta que você anotou e o IP da central.
4. Na central, troque só o destino da Intelbras: tipo IP (não DNS), IP do Home Assistant, porta 9009. Na AMT 2018 E/EG os menus citados nos manuais são 801 (IP), 802 (porta), 803 (DNS) e 830 (habilitar destino e escolher IP ou DNS). Eles variam com o firmware: confira o manual da sua versão.
5. Confira se o app da Intelbras continua funcionando e se a empresa de segurança continua recebendo eventos.

Para desfazer, volte o destino para os valores anotados.

### De onde vem o estado

| Fonte | O que informa |
|-------|---------------|
| Eventos que a central envia | Arme, desarme, disparo (com zona), falhas. Imediato |
| Consulta de status (padrão: a cada 10 s) | Zonas abertas, sirene, PGM, energia, partições |

Com o intervalo em `0`, o Home Assistant nunca envia consultas à central: só escuta. Nesse caso as zonas abertas só atualizam quando o app oficial consulta o status. Comandos dados pelas entidades (armar, sirene, PGM) continuam sendo enviados.

### Exemplos de gatilho

```yaml
# Alarme disparou
triggers:
  - trigger: state
    entity_id: alarm_control_panel.amt_porta_9009_central
    to: triggered

# Disparo da zona 3
triggers:
  - trigger: event
    event_type: intelbras_amt_event
    event_data:
      type: alarm
      zone_user: 3
```

Tipos: `armed`, `armed_stay`, `disarmed`, `alarm`, `alarm_restored`, `other`, `other_restored`. Os dados trazem `code`, `qualifier`, `partition`, `zone_user` (zona ou usuário) e `description`.

### Limitações

- Se o Home Assistant parar, o acesso pelo app Intelbras para junto. O destino da empresa de segurança não passa por ele.
- Se o servidor original estiver fora do ar ou faltar internet, o proxy derruba a conexão para a central tentar de novo, e o estado fica indisponível. Assim nenhum evento é dado como entregue sem ter sido.
- O que a central enviar pelo chip (GPRS) não passa pelo proxy.
- O modo stay só é conhecido pelo evento de arme. Após reiniciar o Home Assistant, aparece como `armed_away` até o próximo arme.
- Após 3 consultas sem resposta, ou uma recusa de senha, as consultas param. Os eventos continuam.

## Modelos Suportados

| Modelo | Zonas | Partições | PGMs | Status |
|--------|-------|-----------|------|--------|
| AMT 4010 SMART | 64 | 4 | 19 | ✅ Testado |
| AMT 2018 | 18 | 4 | 19 | 🔄 Deve funcionar |
| AMT 2018 E/EG | 48 | 2 | 2 | 🧪 Só no modo proxy; testado apenas com central simulada |
| AMT 1016 | 16 | 4 | 19 | 🔄 Deve funcionar |

## Instalação

### HACS (Recomendado)

1. Clique no botão acima **"Adicionar repositório ao HACS"**, ou:
2. Abra o HACS no Home Assistant
3. Clique em "Integrações"
4. Clique no menu ⋮ (três pontos) → "Repositórios personalizados"
5. Adicione `robsonfelix/intelbras-amt-hass-integration` como "Integração"
6. Procure por "Intelbras AMT" e clique em "Instalar"
7. Reinicie o Home Assistant

### Instalação Manual

1. Baixe a última versão do [GitHub Releases](https://github.com/robsonfelix/intelbras-amt-hass-integration/releases)
2. Copie a pasta `custom_components/intelbras_amt` para o diretório `config/custom_components/` do seu Home Assistant
3. Reinicie o Home Assistant

## Configuração

### 1. Configurar a Central AMT

Configure sua central AMT para conectar ao Home Assistant:

1. Acesse o menu de programação da central
2. Configure o **IP de destino** com o endereço IP do Home Assistant
3. Configure a **porta de destino**: `9009`
4. Anote a **senha de acesso remoto** (4-6 dígitos)

> **Nota**: A central precisa ter módulo Ethernet configurado e conectado à mesma rede do Home Assistant.

### 2. Adicionar a Integração no Home Assistant

1. Vá em **Configurações** → **Dispositivos e Serviços**
2. Clique em **+ Adicionar Integração**
3. Procure por "Intelbras AMT"
4. Preencha:
   - **Porta**: Porta TCP para escutar (padrão: `9009`)
   - **Senha**: Senha de acesso remoto configurada na central

### 3. Segurança

Todos os painéis de alarme (central e partições) requerem **código numérico** para armar/desarmar. Este código é a mesma senha de acesso remoto configurada na central. Isso garante que mesmo usuários com acesso ao Home Assistant precisem saber a senha para controlar o alarme.

## Entidades Criadas

### Painéis de Alarme
| Entidade | Descrição |
|----------|-----------|
| `alarm_control_panel.amt_porta_XXXX_central` | Painel principal (requer código) |
| `alarm_control_panel.amt_porta_XXXX_particao_a` | Partição A (requer código) |
| `alarm_control_panel.amt_porta_XXXX_particao_b` | Partição B (requer código) |
| `alarm_control_panel.amt_porta_XXXX_particao_c` | Partição C (requer código) |
| `alarm_control_panel.amt_porta_XXXX_particao_d` | Partição D (requer código) |

Estados: `disarmed`, `armed_away`, `armed_home`, `triggered`

### Switches (Controles)
| Entidade | Descrição |
|----------|-----------|
| `switch.amt_*_sirene` | Ligar/desligar sirene |
| `switch.amt_*_pgm_N` | Ativar/desativar PGM (1-19) |

### Sensores Binários - Zonas
| Entidade | Quantidade | Descrição |
|----------|------------|-----------|
| `binary_sensor.amt_*_zona_N` | 64 | Zona aberta |
| `binary_sensor.amt_*_zona_N_violada` | 64 | Zona violada |
| `binary_sensor.amt_*_zona_N_anulada` | 64 | Zona anulada (bypass) |
| `binary_sensor.amt_*_zona_N_tamper` | 18 | Zona com tamper |
| `binary_sensor.amt_*_zona_N_curto_circuito` | 18 | Zona em curto-circuito |
| `binary_sensor.amt_*_zona_N_bateria_fraca` | 40 | Bateria fraca (sensor sem fio) |

### Sensores Binários - Status
| Entidade | Descrição |
|----------|-----------|
| `binary_sensor.amt_*_energia_ac` | Energia AC conectada |
| `binary_sensor.amt_*_bateria_conectada` | Bateria conectada |
| `binary_sensor.amt_*_sirene` | Sirene ativa |
| `binary_sensor.amt_*_problema` | Indicador de problema |
| `binary_sensor.amt_*_bateria_fraca` | Bateria da central fraca |
| `binary_sensor.amt_*_bateria_ausente` | Bateria ausente |
| `binary_sensor.amt_*_bateria_em_curto` | Bateria em curto-circuito |
| `binary_sensor.amt_*_sobrecarga_aux` | Sobrecarga na saída auxiliar |
| `binary_sensor.amt_*_fio_sirene_cortado` | Fio da sirene cortado |
| `binary_sensor.amt_*_sirene_em_curto` | Sirene em curto-circuito |
| `binary_sensor.amt_*_linha_telefonica_cortada` | Linha telefônica cortada |
| `binary_sensor.amt_*_falha_de_comunicacao` | Falha de comunicação |

### Sensores
| Entidade | Descrição |
|----------|-----------|
| `sensor.amt_*_nivel_da_bateria` | Nível da bateria (%) |
| `sensor.amt_*_modelo` | Nome do modelo |
| `sensor.amt_*_firmware` | Versão do firmware |
| `sensor.amt_*_zonas_abertas` | Quantidade de zonas abertas |
| `sensor.amt_*_zonas_violadas` | Quantidade de zonas violadas |
| `sensor.amt_*_zonas_anuladas` | Quantidade de zonas anuladas |

### Botões
| Entidade | Descrição |
|----------|-----------|
| `button.amt_*_armar_stay` | Armar em modo stay |
| `button.amt_*_anular_zonas_abertas` | Anular todas as zonas abertas |

## Opções

| Opção | Padrão | Descrição |
|-------|--------|-----------|
| scan_interval | 1 | Intervalo de atualização em segundos |

## Solução de Problemas

### Central Não Conecta

1. Verifique se o IP do Home Assistant está configurado corretamente na central
2. Confirme que a porta 9009 está acessível (firewall)
3. Verifique se a central tem conexão de rede
4. Veja os logs para mensagens de conexão

### Senha Incorreta

Se receber erro de senha incorreta:
1. Confirme a senha de acesso remoto configurada na central
2. A senha deve ter 4-6 dígitos numéricos
3. Reconfigure a integração com a senha correta

### Entidades Indisponíveis

- Verifique se a central está conectada (aguarde até 60s)
- Verifique os logs do Home Assistant para erros
- A integração reconecta automaticamente quando a central reconecta

### Debug Logging

Adicione ao `configuration.yaml`:

```yaml
logger:
  default: info
  logs:
    custom_components.intelbras_amt: debug
```

## CLI Control Port (Desenvolvedor)

> **Atenção**: esta porta não tem autenticação. Sem `password` no corpo, os comandos usam a senha salva, inclusive para desarmar. Ela não é aberta no modo proxy.

A integração expõe uma porta HTTP (9019) para testes de protocolo via linha de comando.

### Porta de Controle

| Porta | Descrição |
|-------|-----------|
| 9009 | Porta TCP para conexão do painel AMT |
| 9019 | Porta HTTP REST API para controle via CLI |

### Endpoints da API

| Metodo | Endpoint | Descrição | Body |
|--------|----------|-----------|------|
| GET | `/status` | Status do painel | - |
| GET | `/connected` | Verifica conexão | - |
| POST | `/command/raw` | Comando hex | `{"command": "41 35", "password": "1234"}` |
| POST | `/command/arm` | Armar | `{"partition": "A", "stay": true, "password": "1234"}` |
| POST | `/command/disarm` | Desarmar | `{"partition": "A", "password": "1234"}` |
| POST | `/command/stay` | Armar stay | `{"password": "1234"}` |
| POST | `/command/siren` | Controlar sirene | `{"action": "on"}` |
| POST | `/command/pgm` | Controlar PGM | `{"number": 1, "action": "on"}` |

### Ferramenta CLI

O arquivo `tools/amt_cli.py` pode ser usado para testar comandos:

```bash
# Status do painel
python tools/amt_cli.py status

# Verificar conexão
python tools/amt_cli.py connected

# Enviar comando raw (status 0x5B)
python tools/amt_cli.py raw "5B" -p 1234

# Testar modo stay da partição A (0x41 0x35)
python tools/amt_cli.py raw "41 35" -p 1234

# Armar partição A em modo stay
python tools/amt_cli.py arm -P A --stay -p 1234

# Desarmar
python tools/amt_cli.py disarm -p 1234

# Controlar sirene
python tools/amt_cli.py siren on
python tools/amt_cli.py siren off

# Controlar PGM
python tools/amt_cli.py pgm 1 on
```

### Uso com curl

```bash
# Status
curl http://localhost:9019/status

# Comando raw
curl -X POST http://localhost:9019/command/raw \
  -H "Content-Type: application/json" \
  -d '{"command": "41 35", "password": "1234"}'

# Armar partição A em stay
curl -X POST http://localhost:9019/command/arm \
  -H "Content-Type: application/json" \
  -d '{"partition": "A", "stay": true, "password": "1234"}'
```

## Protocolo

Esta integração implementa o protocolo ISECNet/ISECMobile da Intelbras.

### Formato do Frame
```
[Tamanho] [0xE9] [0x21] [SENHA_ASCII] [COMANDO] [0x21] [CHECKSUM]
```

- **Senha**: Codificada em ASCII (ex: "1234" = `0x31 0x32 0x33 0x34`)
- **Checksum**: XOR de todos os bytes, depois XOR com 0xFF

### Comandos Principais
| Comando | Código | Descrição |
|---------|--------|-----------|
| Status | `0x5B` | Solicita status completo (54 bytes) |
| Armar | `0x41` | Armar alarme |
| Desarmar | `0x44` | Desarmar alarme |
| Stay | `0x41 0x50` | Armar em modo stay |
| Sirene On | `0x43` | Ligar sirene |
| Sirene Off | `0x63` | Desligar sirene |

## Contribuindo

Contribuições são bem-vindas! Por favor:
1. Faça um fork do repositório
2. Crie uma branch para sua feature
3. Envie um pull request

Se você tem um modelo diferente de central AMT e quer ajudar a adicionar suporte, abra uma issue com:
- Nome do modelo da sua central
- Logs de debug da integração

## Licença

Este projeto está licenciado sob a MIT License - veja o arquivo [LICENSE](LICENSE) para detalhes.

## Créditos

- Originalmente desenvolvido como conversão de um projeto Node-RED para Python
- Protocolo ISECNet/ISECMobile da Intelbras
- Referência adicional do projeto [intelbras-amt-home-assistant](https://github.com/Pehesi97/intelbras-amt-home-assistant) de Pehesi97 para detalhes do protocolo
