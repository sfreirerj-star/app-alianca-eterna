from datetime import datetime, timedelta, timezone
import json
import os
import tomllib
from bs4 import BeautifulSoup
import psycopg2
import requests
import streamlit as st

# --- CONFIGURAÇÃO DA PÁGINA ---
st.set_page_config(
    page_title="Casamento com Propósito - Aliança Eterna",
    page_icon="icone.png",  # ou "icone.ico"
    layout="wide",
)

# --- MODO MANUTENCAO / ATUALIZACAO ---
# Mude para True enquanto estiver mexendo/atualizando o app no GitHub.
# Quando terminar, volte para False para liberar o acesso da liderança e membros.
MODO_MANUTENCAO = False

if MODO_MANUTENCAO:
  st.warning("🚧 **Sistema em Atualização**")
  st.info(
      "Estamos aprimorando o aplicativo da nossa igreja para trazer novidades"
      " para vocês. Por favor, aguarde alguns instantes. O sistema voltará a"
      " funcionar em breve!"
  )
  st.stop()  # Interrompe a execução para que ninguém veja o app incompleto

ARQUIVO_DADOS = "dados_painel.json"


# --- FUNÇÕES DE LIGAÇÃO AO NEON (POSTGRESQL) ---
def _obter_database_url():
  """Obtém a DATABASE_URL a partir do st.secrets, variáveis de ambiente ou .streamlit/secrets.toml."""
  try:
    if hasattr(st, "secrets") and "DATABASE_URL" in st.secrets:
      return str(st.secrets["DATABASE_URL"]).strip()
  except Exception:
    pass

  url_env = os.environ.get("DATABASE_URL")
  if url_env and url_env.strip():
    return url_env.strip()

  caminho_secrets = os.path.join(".streamlit", "secrets.toml")
  if os.path.exists(caminho_secrets):
    try:
      with open(caminho_secrets, "rb") as f:
        data = tomllib.load(f)
        if "DATABASE_URL" in data and str(data["DATABASE_URL"]).strip():
          return str(data["DATABASE_URL"]).strip()
    except Exception:
      pass

  return None


def _conectar_neon():
  """Abre uma ligação ao PostgreSQL do Neon."""
  url = _obter_database_url()
  if not url:
    return None

  url_limpa = url.replace("&channel_binding=require", "").replace(
      "?channel_binding=require&", "?"
  )
  return psycopg2.connect(url_limpa)


@st.cache_data(ttl=120)
def carregar_dados_neon_e_local():
  """Carrega os conteúdos do painel (conteudo_painel) do Neon, com fallback para o JSON local."""
  dados_local = {}
  try:
    if os.path.exists(ARQUIVO_DADOS):
      with open(ARQUIVO_DADOS, "r", encoding="utf-8") as f:
        dados_local = json.load(f)
  except Exception:
    dados_local = {}

  dados_neon = {}
  conn = None
  try:
    conn = _conectar_neon()
    if conn is not None:
      with conn.cursor() as cur:
        cur.execute("SELECT chave, payload FROM conteudo_painel")
        for chave, payload in cur.fetchall():
          if isinstance(payload, dict):
            dados_neon[str(chave)] = payload
  except Exception as e:
    print(f"Aviso ao carregar conteudo_painel do Neon: {e}")
  finally:
    if conn is not None:
      try:
        conn.close()
      except Exception:
        pass

  resultado = dict(dados_local) if isinstance(dados_local, dict) else {}
  resultado.update(dados_neon)
  return resultado


@st.cache_data(ttl=300)
def carregar_planejamento_2027_membro():
  """Carrega o Planeamento Estratégico 2027 a partir do Neon."""
  conn = None
  try:
    conn = _conectar_neon()
    if conn is not None:
      with conn.cursor() as cur:
        cur.execute("SELECT plano FROM planejamento_2027 WHERE id = 1")
        row = cur.fetchone()
        if row and isinstance(row[0], dict):
          return row[0]
  except Exception as e:
    print(f"Aviso ao carregar planejamento_2027 do Neon: {e}")
  finally:
    if conn is not None:
      try:
        conn.close()
      except Exception:
        pass
  return {}


def _parsear_data_evento(data_str):
  """Tenta converter uma string de data (DD/MM/AAAA ou AAAA-MM-DD) em um objeto date."""
  texto = (data_str or "").strip()
  if not texto:
    return None
  candidato = texto[:10].replace("/", "-")
  for formato in ("%d-%m-%Y", "%Y-%m-%d"):
    try:
      return datetime.strptime(candidato, formato).date()
    except ValueError:
      continue
  return None


def _formatar_data_br(data_str):
  """Converte datas para o formato brasileiro DD/MM/AAAA quando possível."""
  texto = (data_str or "").strip()
  dt = _parsear_data_evento(texto)
  if dt is not None:
    return dt.strftime("%d/%m/%Y")
  return texto


def _extrair_eventos_do_plano_2027(plano_dict):
  """Extrai eventos/compromissos cadastrados dentro do dicionário do Planejamento 2027."""
  eventos_extraidos = []
  if not isinstance(plano_dict, dict):
    return eventos_extraidos

  for chave, valor in plano_dict.items():
    if isinstance(valor, list):
      for item in valor:
        if isinstance(item, dict):
          data_str = str(
              item.get("data") or item.get("data_evento") or ""
          ).strip()
          nome_ev = str(
              item.get("evento")
              or item.get("compromisso")
              or item.get("titulo")
              or item.get("descricao")
              or ""
          ).strip()
          foco_str = str(
              item.get("foco")
              or item.get("foco_pastoral")
              or item.get("detalhes")
              or item.get("local")
              or item.get("sugestao")
              or ""
          ).strip()
          status_str = str(
              item.get("status") or item.get("categoria") or "Planejado"
          ).strip()

          if nome_ev or data_str:
            eventos_extraidos.append({
                "data": data_str,
                "evento": nome_ev or str(chave),
                "foco": foco_str,
                "status": status_str,
            })
    elif isinstance(valor, dict):
      eventos_extraidos.extend(_extrair_eventos_do_plano_2027(valor))

  return eventos_extraidos


@st.cache_data(ttl=120)
def carregar_agenda_eventos_membro(plano_dict=None):
  """Carrega eventos de agenda_eventos e do planejamento_2027 no Neon,
  oculta datas passadas, formata em DD/MM/AAAA e ordena cronologicamente."""
  conn = None
  hoje = datetime.now(timezone(timedelta(hours=-3))).date()
  eventos_combinados = []

  # 1. Eventos da tabela agenda_eventos
  try:
    conn = _conectar_neon()
    if conn is not None:
      with conn.cursor() as cur:
        cur.execute("""
                    SELECT data_evento, evento, foco_pastoral, status
                    FROM agenda_eventos
                    ORDER BY id ASC
                """)
        for r in cur.fetchall():
          eventos_combinados.append({
              "data": (r[0] or "").strip(),
              "evento": (r[1] or "").strip(),
              "foco": (r[2] or "").strip(),
              "status": (r[3] or "Planejado").strip(),
          })
  except Exception as e:
    print(f"Aviso ao carregar agenda_eventos do Neon: {e}")
  finally:
    if conn is not None:
      try:
        conn.close()
      except Exception:
        pass

  # 2. Eventos/compromissos vindos do Planejamento 2027
  for ev in _extrair_eventos_do_plano_2027(plano_dict or {}):
    eventos_combinados.append(ev)

  # 3. Filtra datas passadas, formata em DD/MM/AAAA, remove duplicatas e ordena
  itens_com_chave = []
  vistos = set()

  for ordem_original, ev in enumerate(eventos_combinados):
    data_bruta = ev.get("data", "").strip()
    dt = _parsear_data_evento(data_bruta)

    if dt is not None and dt < hoje:
      continue

    data_formatada = _formatar_data_br(data_bruta)
    nome_ev = ev.get("evento", "").strip()
    foco_ev = ev.get("foco", "").strip()
    status_ev = ev.get("status", "Planejado").strip()

    chave_unica = (data_formatada, nome_ev, foco_ev)
    if chave_unica not in vistos:
      vistos.add(chave_unica)
      chave_ordenacao = (
          0 if dt is not None else 1,
          dt if dt is not None else datetime.max.date(),
          ordem_original,
      )
      itens_com_chave.append((
          chave_ordenacao,
          {
              "data": data_formatada,
              "evento": nome_ev,
              "foco": foco_ev,
              "status": status_ev,
          },
      ))

  itens_com_chave.sort(key=lambda par: par[0])
  return [ev for _, ev in itens_com_chave]


# --- CARREGAMENTO DE DADOS DO PAINEL COM SEGURANÇA ---
dados = carregar_dados_neon_e_local()

# Recupera os blocos cadastrados pelo pastor/liderança
estudo = dados.get("estudo", {})
if not isinstance(estudo, dict):
  estudo = {}

recado = dados.get("recado", {})
if not isinstance(recado, dict):
  recado = {}

casais_msg = dados.get("casais_msg", {})
if not isinstance(casais_msg, dict):
  casais_msg = {}


# --- BUSCA AUTOMÁTICA DO DEVOCIONAL DIÁRIO DO SITE ---
@st.cache_data(ttl=300)
def buscar_devocional_site():
  # Fuso horário oficial do Brasil (UTC-3)
  fuso_brasil = timezone(timedelta(hours=-3))
  hoje = datetime.now(fuso_brasil)

  dia_atual = hoje.day
  mes_atual = hoje.strftime("%m")
  ano_atual = hoje.strftime("%Y")
  data_formatada = hoje.strftime("%d/%m/%Y")

  # Meses por extenso para achar exato como o site publica ("12 de Setembro de 2026")
  meses_pt = {
      "01": "Janeiro",
      "02": "Fevereiro",
      "03": "Março",
      "04": "Abril",
      "05": "Maio",
      "06": "Junho",
      "07": "Julho",
      "08": "Agosto",
      "09": "Setembro",
      "10": "Outubro",
      "11": "Novembro",
      "12": "Dezembro",
  }
  string_data_site = f"{dia_atual} de {meses_pt.get(mes_atual, '')} de {ano_atual}"

  url = f"https://www.devocionaldiario.com.br/index.php?nMes={mes_atual}&nAno={ano_atual}"

  try:
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        )
    }
    response = requests.get(url, headers=headers, timeout=5)
    if response.status_code == 200:
      soup = BeautifulSoup(response.text, "html.parser")

      # Procura especificamente pelo título/cabeçalho da data no corpo do site (ex: "12 de Setembro de 2026")
      texto_encontrado = ""
      elementos = soup.find_all(["div", "article", "section", "p", "span", "h3"])

      for el in elementos:
        if string_data_site.lower() in el.text.lower():
          parent = el.find_parent(["div", "article"])
          if parent:
            texto_encontrado = parent.get_text().strip()
          else:
            texto_encontrado = el.text.strip()
          break

      if not texto_encontrado:
        for el in elementos:
          if f"Dia {dia_atual}" in el.text:
            texto_encontrado = el.text.strip()
            break

      if texto_encontrado:
        return {
            "data": data_formatada,
            "titulo": f"Devocional Diário — {data_formatada}",
            "versiculo": "Palavra de Reflexão para Hoje",
            "texto": texto_encontrado[:500] + "...",
            "link_original": url,
        }
  except Exception:
    pass

  # Fallback seguro caso ocorra algum erro na leitura
  return {
      "data": data_formatada,
      "titulo": f"Devocional Diário — {data_formatada}",
      "versiculo": (
          '"Então, me invocareis, passareis a orar a mim, e eu vos ouvirei."'
          " — Jeremias 29:12"
      ),
      "texto": (
          "Buscando ao Senhor de todo o coração com fé e esperança na Sua"
          " Palavra."
      ),
      "link_original": url,
  }


dev = buscar_devocional_site()
plano_2027 = carregar_planejamento_2027_membro()
agenda_eventos = carregar_agenda_eventos_membro(plano_2027)

# --- INTERFACE DO APLICATIVO DOS MEMBROS ---
st.title("Aliança Eterna")
st.markdown("*Aplicativo Oficial da Família e do Ministério de Casais*")
st.markdown("---")

# 1. Estudo da Palavra
texto_estudo = estudo.get("texto") or estudo.get("sugestao")
if texto_estudo:
  st.markdown("### 📖 Estudo da Palavra")
  destino_estudo = estudo.get("destino", "Toda a Igreja")
  st.markdown(f"📌 **Destino:** `{destino_estudo}`")
  st.info(texto_estudo)
  st.markdown("---")

# 2. Recados e Avisos Pastorais
texto_recado = recado.get("texto") or recado.get("mensagem")
if texto_recado:
  st.markdown("### 📢 Recados e Avisos do Pastor")
  destino_recado = recado.get("destino", "Toda a Igreja")
  st.markdown(f"📌 **Destino:** `{destino_recado}`")
  st.success(texto_recado)
  st.markdown("---")

# 3. Recado Direto aos Casais (Ministério de Casais)
texto_casais = casais_msg.get("texto") or casais_msg.get("mensagem")
if texto_casais:
  st.markdown("### 💍 Recado do Ministério para os Casais")
  st.markdown("📌 **Destino:** `Apenas para os Casais`")
  st.warning(texto_casais)
  st.markdown("---")

# 4. Devocional Diário Automatizado da Internet
st.markdown("### 📅 Devocional Diário")
st.write(f"**Data:** {dev.get('data')}")
st.markdown(f"#### {dev.get('titulo')}")
st.markdown(f"*{dev.get('versiculo')}*")
st.write(dev.get("texto"))

# Botão para ler completo no site oficial
if dev.get("link_original"):
  st.markdown("---")
  st.markdown(
      f"""
    <div style="text-align: center; margin: 20px 0;">
        <a href="{dev.get('link_original')}" target="_blank" style="display:inline-block; padding:12px 24px; font-size:16px; font-weight:bold; color:white; background-color:#FF0000; text-align:center; text-decoration:none; border-radius:8px; box-shadow: 0px 4px 6px rgba(0,0,0,0.1);">
            📖 Ler Devocional Completo no Site Oficial
        </a>
    </div>
    """,
      unsafe_allow_html=True,
  )

# 4.1 Planejamento Estratégico 2027 (se disponível no Neon)
if plano_2027:
  st.markdown("---")
  with st.expander("🗓️ Planejamento Estratégico 2027 — Ministério de Casais"):
    fundamento = plano_2027.get("fundamento", {})
    if fundamento:
      st.info(
          f"**{fundamento.get('titulo', 'Amor como Fundamento')}**"
          f" ({fundamento.get('versiculo', '1 Coríntios 13:1-2')}): "
          f"{fundamento.get('texto', '')}"
      )

    grupos = plano_2027.get("grupos_alvo", [])
    if grupos:
      st.markdown("#### 👥 Grupos do Ministério")
      for grp in grupos:
        st.markdown(
            f"- **{grp.get('nome')}** ({grp.get('publico')}): {grp.get('foco')}"
        )

    modulos = plano_2027.get("modulos_bimestrais", [])
    if modulos:
      st.markdown("#### 📚 Módulos Bimestrais 2027")
      for mod in modulos:
        st.markdown(
            f"- **{mod.get('bimestre')} — {mod.get('tema')}:** {mod.get('foco')}"
        )

    datas_destaque = plano_2027.get("datas_comemorativas_2027", [])
    if datas_destaque:
      st.markdown("#### 🎉 Datas em Destaque (2027)")
      for dt_item in datas_destaque:
        st.markdown(
            f"- **{dt_item.get('data')} — {dt_item.get('evento')}:**"
            f" {dt_item.get('sugestao')}"
        )

# 4.2 Agenda de Eventos do Planejamento
if agenda_eventos:
  st.markdown("---")
  st.markdown("### 📅 Agenda de Eventos — Planejamento")
  for ev in agenda_eventos:
    titulo_ev = f"**{ev['data']}** — {ev['evento']} (`{ev['status']}`)"
    with st.expander(titulo_ev):
      if ev["foco"]:
        st.markdown(f"**Foco Pastoral:** {ev['foco']}")
      else:
        st.caption("Sem foco pastoral adicional cadastrado.")

# 5. Participação e Cadastros
st.markdown("---")
st.markdown("### 📝 Participação e Cadastros")
st.write(
    "Deseja atualizar seus dados ou participar ativamente do nosso ministério de"
    " casais? Basta apenas um dos cônjuges fazer o preenchimento. Clique no"
    " botão abaixo:"
)
st.markdown(
    """
<div style="margin: 15px 0;">
    <a href="https://docs.google.com/forms/d/e/1FAIpQLScOhLmBiUcKmM6hYTGO9NExTeNGgLSyj-HaeT6QgAWsUilhcg/viewform?usp=header" target="_blank" style="display:inline-block; padding:12px 24px; font-size:16px; font-weight:bold; color:white; background-color:#007BFF; text-align:center; text-decoration:none; border-radius:8px; box-shadow: 0px 4px 6px rgba(0,0,0,0.1);">
        📋 Preencher Formulário / Cadastro
    </a>
</div>
""",
    unsafe_allow_html=True,
)

# 6. Rodapé de Redes Sociais / Contato
st.markdown("---")
st.markdown("### 🌐 Redes Sociais e Contato")
st.markdown(
    "Acompanhe nossos cultos, avisos e a programação oficial no Instagram da"
    " igreja:"
)
st.markdown(
    """
<div style="margin: 15px 0;">
    <a href="https://www.instagram.com/admapsede?utm_source=ig_web_button_share_sheet&lqvp=ZDNlZDc0MzIxNw==" target="_blank" style="display:inline-block; padding:12px 24px; font-size:16px; font-weight:bold; color:white; background-color:#E1306C; text-align:center; text-decoration:none; border-radius:8px; box-shadow: 0px 4px 6px rgba(0,0,0,0.1);">
        📸 Acessar Instagram @admucuripe
    </a>
</div>
""",
    unsafe_allow_html=True,
)