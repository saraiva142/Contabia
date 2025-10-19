import os
import re
import json
import streamlit as st
import requests
from reportlab.lib.pagesizes import letter
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import inch
import io
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# Tentar carregar .env automaticamente (opcional; requires python-dotenv)
try:
    from dotenv import load_dotenv, find_dotenv  # type: ignore
    load_dotenv(find_dotenv())
except Exception:
    # não interrompe a execução; apenas sugere instalação na UI
    DOTENV_AVAILABLE = False
else:
    DOTENV_AVAILABLE = True

st.set_page_config(page_title="ContAI - IA Contábil", page_icon="💼", layout="centered")

st.title("💼 ContAI — Seu Agente Contábil Inteligente")
st.markdown("Interprete operações e gere lançamentos contábeis. Suporta Groq (Llama 3.1) ou parser local como fallback.")

# Sidebar: configuração de API
st.sidebar.markdown("## Configurações")
if not DOTENV_AVAILABLE:
    st.sidebar.warning("Para carregar automaticamente o arquivo .env instale: pip install python-dotenv")

# Ler e sanitizar a chave de ambiente (remove espaços e aspas acidentais)
_raw_key = os.getenv("GROQ_API_KEY", "")
GROQ_API_KEY = _raw_key.strip().strip('"').strip("'")

# URL padrão (também pode vir da env/API_URL)
api_url_default = os.getenv("API_URL", "https://api.groq.com/openai/v1/chat/completions")
api_url = st.sidebar.text_input("API URL", value=api_url_default)

# Permitir colar a chave na UI (não persiste em disco)
input_key = st.sidebar.text_input(
    "GROQ API Key (cole para teste)", 
    value="" if GROQ_API_KEY == "" else "********", 
    type="password"
)
# Se o usuário colou uma chave nova, use-a
if input_key and input_key != "********":
    GROQ_API_KEY = input_key.strip().strip('"').strip("'")

use_local_fallback = st.sidebar.checkbox("Habilitar parser local (fallback automático)", value=True)
timeout_seconds = st.sidebar.number_input("Timeout (s)", value=60, min_value=5, max_value=300, step=5)

# Entrada do usuário
contexto = st.text_area(
    "Descreva o que aconteceu (ex: 'Comprei um monitor Dell por R$1200 para o escritório.')",
    height=160,
    placeholder="Digite aqui..."
)

def call_with_retries(url, payload, headers=None, timeout=60, retries=3):
    session = requests.Session()
    retry = Retry(total=retries, backoff_factor=1, status_forcelist=[429,500,502,503,504], allowed_methods=["POST"])
    session.mount("https://", HTTPAdapter(max_retries=retry))
    return session.post(url, json=payload, headers=headers, timeout=timeout)

def local_fallback_parse(text):
    """Parser local simples quando a API não estiver disponível."""
    m = re.search(r'R\$?\s*([\d\.,]+)', text)
    valor = 0.0
    if m:
        try:
            valor = float(m.group(1).replace('.', '').replace(',', '.'))
        except Exception:
            valor = 0.0
    lower = text.lower()
    if "comprei" in lower or "comprado" in lower:
        tipo = "compra"
    elif "vend" in lower:
        tipo = "venda"
    elif "serviço" in lower or "servico" in lower:
        tipo = "serviço"
    else:
        tipo = "desconhecido"
    categoria = "ativo imobilizado" if any(k in lower for k in ("monitor", "computador", "impressora")) else "despesa operacional"
    return {
        "tipo_operacao": tipo,
        "descricao": text,
        "valor": valor,
        "categoria_contabil": categoria,
        "acao_sugerida": "registrar_despesa" if tipo == "compra" else "registrar_receita",
        "comentario_resumido": (text[:200] + ("..." if len(text) > 200 else ""))
    }

def generate_pdf(data, filename="relatorio_contabil.pdf"):
    doc = SimpleDocTemplate(filename, pagesize=letter)
    styles = getSampleStyleSheet()
    story = []

    story.append(Paragraph("Relatório Contábil - Análise de Operação", styles['h1']))
    story.append(Spacer(1, 0.2 * inch))

    for key, value in data.items():
        story.append(Paragraph(f"<b>{key.replace('_', ' ').title()}:</b>", styles['h3']))
        if isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    for sub_key, sub_value in item.items():
                        story.append(Paragraph(f"&nbsp;&nbsp;&nbsp;&nbsp;<b>{sub_key.replace('_', ' ').title()}:</b> {sub_value}", styles['Normal']))
                else:
                    story.append(Paragraph(f"&nbsp;&nbsp;&nbsp;&nbsp;{item}", styles['Normal']))
        elif isinstance(value, dict):
            for sub_key, sub_value in value.items():
                story.append(Paragraph(f"&nbsp;&nbsp;&nbsp;&nbsp;<b>{sub_key.replace('_', ' ').title()}:</b> {sub_value}", styles['Normal']))
        else:
            story.append(Paragraph(str(value), styles['Normal']))
        story.append(Spacer(1, 0.1 * inch))

    doc.build(story)
    return filename

def mask_key(key):
    if not key:
        return ""
    if len(key) <= 8:
        return "*" * len(key)
    return ("*" * 8) + key[-4:]

if st.button("🔍 Analisar Operação") and contexto:
    with st.spinner("Analisando..."):
        prompt = f"""
Você é um assistente contábil.
Analise o texto abaixo e retorne o resultado em formato JSON com os seguintes campos:

            - id_transacao (string, UUID ou identificador único)
            - data_operacao (string, formato YYYY-MM-DD)
            - tipo_operacao (string: compra, venda, serviço, pagamento, recebimento, etc.)
            - descricao_detalhada (string)
            - valor_total (número, com duas casas decimais)
            - moeda (string, ex: BRL)
            - categoria_contabil (string: ativo, passivo, receita, despesa, patrimônio_liquido)
            - sub_categoria_contabil (string, ex: ativo_imobilizado, despesa_operacional, receita_venda)
            - acao_sugerida (string: registrar_lancamento, emitir_nota, gerar_boleto, etc.)
            - comentario_gerencial (string, resumo natural do que aconteceu para fins gerenciais)
            - lancamentos_contabeis (array de objetos, cada objeto com 'conta_debito', 'conta_credito', 'valor', 'historico')

Texto: "{contexto}"

Responda apenas com um JSON válido.
"""

        payload = {
            "model": "llama-3.3-70b-versatile",
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.2
        }

        # Se não tem chave, usar fallback local (se permitido)
        if not GROQ_API_KEY:
            st.error("Chave GROQ não encontrada. Cole a chave na barra lateral ou defina a variável de ambiente GROQ_API_KEY.")
            if use_local_fallback:
                resultado = local_fallback_parse(contexto)
                st.warning("⚠️ Resultado vindo do parser local (fallback).")
                st.json(resultado)
            else:
                st.info("Ative o fallback local ou forneça uma chave válida.")

        headers = {"Authorization": f"Bearer {GROQ_API_KEY}", "Content-Type": "application/json"}

        try:
            resp = call_with_retries(api_url, payload, headers=headers, timeout=timeout_seconds)
        except requests.exceptions.RequestException as e:
            st.error(f"Erro de conexão ao chamar a API: {e}")
            if use_local_fallback:
                resultado = local_fallback_parse(contexto)
                st.warning("⚠️ Resultado vindo do parser local (fallback).")
                st.json(resultado)

        # Tratamento de respostas comuns
        if resp.status_code == 401:
            st.error("401 Unauthorized — chave inválida ou sem permissão.")
            st.info(f"Chave usada (mascarada): {mask_key(GROQ_API_KEY)}")
            # mostrar corpo truncado para ajudar debug (sem expor a chave)
            try:
                body = resp.text
                st.code(body[:2000])
            except Exception:
                pass
            if use_local_fallback:
                resultado = local_fallback_parse(contexto)
                st.warning("⚠️ Resultado vindo do parser local (fallback).")
                st.json(resultado)

        try:
            resp.raise_for_status()
        except requests.exceptions.HTTPError as e:
            st.error(f"Erro HTTP ao chamar a API: {e} (status {resp.status_code})")
            try:
                st.code(resp.text[:2000])
            except Exception:
                pass
            if use_local_fallback:
                resultado = local_fallback_parse(contexto)
                st.warning("⚠️ Resultado vindo do parser local (fallback).")
                st.json(resultado)

        # Tentar interpretar o JSON retornado pela API
        try:
            data = resp.json()
        except ValueError:
            st.warning("Resposta da API não é JSON. Mostrando conteúdo bruto:")
            st.code(resp.text[:2000])
            if use_local_fallback:
                resultado = local_fallback_parse(contexto)
                st.warning("⚠️ Resultado vindo do parser local (fallback).")
                st.json(resultado)

        # Extrair texto do content dependendo do formato
        conteudo = None
        try:
            # formato tipo OpenAI/Groq: choices -> [ { message: { content: ... } } ]
            conteudo = data.get("choices", [])[0].get("message", {}).get("content")
        except Exception:
            conteudo = None

        if conteudo is None:
            # tentar outro caminho: data["content"] ou data.get("responses")
            conteudo = data.get("content") or json.dumps(data)

        # SANITIZAÇÃO: remover fences Markdown e extrair primeiro objeto JSON encontrado
        cleaned = None
        if isinstance(conteudo, str):
            s = conteudo.strip()
            # remover blocos ```json ... ``` ou ``` ... ```
            s = re.sub(r'^```(?:json)?\s*', '', s, flags=re.I)
            s = re.sub(r'\s*```$', '', s)
            # também remover possível fence com três aspas simples/duplas
            s = re.sub(r'^["\']{3}', '', s)
            s = re.sub(r'["\']{3}$', '', s)
            # extrair primeiro { ... } por posição (mais simples e robusto para respostas comuns)
            first = s.find('{')
            last = s.rfind('}')
            if first != -1 and last != -1 and last > first:
                cleaned = s[first:last+1].strip()
            else:
                cleaned = s
        else:
            cleaned = json.dumps(conteudo)

        # A resposta deve ser um JSON string — tentar carregar a versão limpa
        try:
            resultado = json.loads(cleaned)
            st.success("✅ Análise concluída com sucesso!")

            st.subheader("Resumo da Operação:")
            st.write(f"**ID da Transação:** {resultado.get('id_transacao', 'N/A')}")
            st.write(f"**Data da Operação:** {resultado.get('data_operacao', 'N/A')}")
            st.write(f"**Tipo de Operação:** {resultado.get('tipo_operacao', 'N/A')}")
            st.write(f"**Descrição Detalhada:** {resultado.get('descricao_detalhada', 'N/A')}")
            st.write(f"**Valor Total:** {resultado.get('valor_total', 'N/A')} {resultado.get('moeda', 'N/A')}")
            st.write(f"**Categoria Contábil:** {resultado.get('categoria_contabil', 'N/A')} - {resultado.get('sub_categoria_contabil', 'N/A')}")
            st.write(f"**Ação Sugerida:** {resultado.get('acao_sugerida', 'N/A')}")
            st.write(f"**Comentário Gerencial:** {resultado.get('comentario_gerencial', 'N/A')}")

            lancamentos = resultado.get("lançamentos_contabeis", [])
            if lancamentos:
                st.subheader("Lançamentos Contábeis Sugeridos:")
                for i, lancamento in enumerate(lancamentos):
                    st.markdown(f"**Lançamento {i+1}:**")
                    st.write(f"- Débito: {lancamento.get('conta_debito', 'N/A')}")
                    st.write(f"- Crédito: {lancamento.get('conta_credito', 'N/A')}")
                    st.write(f"- Valor: {lancamento.get('valor', 'N/A')}")
                    st.write(f"- Histórico: {lancamento.get('historico', 'N/A')}")

            # Gerar PDF e oferecer para download
            pdf_filename = generate_pdf(resultado)
            with open(pdf_filename, "rb") as f:
                st.download_button(
                    label="Baixar Relatório Contábil (PDF)",
                    data=f,
                    file_name=pdf_filename,
                    mime="application/pdf"
                )

            with st.expander("Ver JSON Completo"): # Adiciona um expansor para o JSON completo
                st.json(resultado)
        except Exception:
            # Se não for JSON, mostrar retorno bruto e oferecer fallback
            st.warning("⚠️ A resposta do modelo não estava em JSON válido. Veja o retorno bruto:")
            st.code(cleaned[:2000] if isinstance(cleaned, str) else str(cleaned)[:2000])
            if use_local_fallback:
                resultado = local_fallback_parse(contexto)
                st.warning("⚠️ Resultado vindo do parser local (fallback).")
                st.json(resultado)
else:
    st.info("Digite um contexto e clique em **Analisar Operação** para começar.")