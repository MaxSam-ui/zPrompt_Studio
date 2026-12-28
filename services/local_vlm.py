# services/local_vlm.py

import re
from PIL import Image

from core import log, sessione
from core.model_cache import get_cache_dir
from services.model_load_progress import load_with_progress
from services.vlm_loader import (
    _carica_modello_se_necessario,
    _normalizza_nome_modello,
    _ottieni_tokenizer,
    _ottieni_testi_vlm,
    _e_processore_multimodale,
    _prepara_input_sicuro,
    libera_memoria_vlm,
    ottieni_modelli_disponibili,
    warm_up_vlm,
    InterruptCriteria,
)
from transformers import TextIteratorStreamer, StoppingCriteriaList
from utils.generation_stream import stream_generation
from utils.model_chat import format_model_chat
from utils.prompt_templates import compose_system, render_template, system_template
from utils.vlm_status import VLMStatus


def _costruisci_messaggi_vlm(is_multimodale, sistema_prompt, user_text, immagine_pil=None, include_image=False):
    messages = []
    if sistema_prompt and sistema_prompt.strip():
        if is_multimodale:
            messages.append({"role": "system", "content": [{"type": "text", "text": sistema_prompt.strip()}]})
        else:
            messages.append({"role": "system", "content": sistema_prompt.strip()})

    if is_multimodale:
        content = []
        if include_image and isinstance(immagine_pil, Image.Image):
            content.append({"type": "image", "image": immagine_pil})
        content.append({"type": "text", "text": user_text})
        messages.append({"role": "user", "content": content})
    else:
        messages.append({"role": "user", "content": user_text})
    return messages


def _formatta_prompt_fallback(sistema_prompt, user_text):
    testo = ""
    if sistema_prompt and sistema_prompt.strip():
        testo += f"System: {sistema_prompt.strip()}\n\n"
    return testo + f"User: {user_text}\nAssistant: "


def _esegui_inferenza_vlm(
    modello_selezionato,
    user_text,
    *,
    ready_status_key,
    running_status_key,
    error_key,
    error_default,
    log_label,
    sistema_prompt=None,
    immagine_pil=None,
    include_image_in_messages=False,
    max_new_tokens=1024,
    timeout=None,
    preserve_content=False,
):
    from services import comfyui_manager
    import services.vlm_loader as loader

    comfyui_manager.start_generation()
    nome_reale = _normalizza_nome_modello(modello_selezionato)
    d = _ottieni_testi_vlm()

    if loader._modello_corrente is None or loader._nome_modello_caricato != nome_reale:
        yield VLMStatus(d.get("vlm_loading", "..."))
    else:
        yield VLMStatus(d.get(ready_status_key, "..."))

    try:
        model, processor = yield from load_with_progress(_carica_modello_se_necessario, nome_reale, get_cache_dir(), d)
        # Loading can take minutes: honour a stop requested in the meantime.
        if comfyui_manager.vlm_interrotto:
            return
        comfyui_manager.start_generation(reset_interrupt=False)

        device = next(model.parameters()).device
        yield VLMStatus(d.get(running_status_key, "..."))

        is_multimodale = _e_processore_multimodale(processor)
        if include_image_in_messages and immagine_pil is not None and not is_multimodale:
            log.registra("⚠️ Selected model is text-only and does not support image analysis. The image will be ignored.")

        messages = _costruisci_messaggi_vlm(
            is_multimodale,
            sistema_prompt,
            user_text,
            immagine_pil=immagine_pil,
            include_image=include_image_in_messages,
        )

        try:
            testo_formattato = format_model_chat(processor, messages, nome_reale)
        except Exception as ex_template:
            log.registra(f"VLM: apply_chat_template unsupported ({ex_template}). Using plain text fallback.", "WARNING")
            testo_formattato = _formatta_prompt_fallback(sistema_prompt, user_text)

        inputs = _prepara_input_sicuro(processor, testo_formattato, immagine_pil, device)

        tokenizer_reale = _ottieni_tokenizer(processor)
        streamer = TextIteratorStreamer(tokenizer_reale, skip_prompt=True, skip_special_tokens=True, timeout=0.2)

        generation_kwargs = dict(
            **inputs,
            streamer=streamer,
            max_new_tokens=int(max_new_tokens),
            do_sample=True,
            temperature=0.75,
            repetition_penalty=1.15,
            stopping_criteria=StoppingCriteriaList([InterruptCriteria()]),
        )

        # Compilation translates/reformats an existing scene rather than inventing
        # one. Avoid sampling and repetition penalties that encourage synonyms
        # or new details instead of faithfully repeating supplied descriptions.
        if preserve_content:
            generation_kwargs.update(do_sample=False, repetition_penalty=1.0)
            generation_kwargs.pop("temperature", None)

        accumulato = ""
        for new_text in stream_generation(
            model.generate,
            generation_kwargs,
            streamer,
            should_stop=lambda: comfyui_manager.vlm_interrotto or not comfyui_manager.generazione_attiva,
            timeout=timeout,
        ):
            accumulato += new_text
            yield accumulato

    except Exception as e:
        log.registra(f"{log_label}: {e}", "ERROR")
        yield d.get(error_key, error_default).format(error=str(e))
    finally:
        comfyui_manager.end_generation()


def genera_prompt_immagine(immagine_pil, sistema_prompt, suggerimenti_utente, modello_selezionato, timeout=None, max_new_tokens=1024):
    # Only visual tasks requesting English: subject/dialogue tasks can retain
    # their own output language. Repeat the contract after the source material.
    if re.search(r'\bEnglish\b', sistema_prompt or '', re.I):
        from utils.prompt_language import english_visual_request
        sistema_prompt, suggerimenti_utente = english_visual_request(
            sistema_prompt, suggerimenti_utente or 'Describe the image.')

    user_text = suggerimenti_utente if suggerimenti_utente else "Describe the image."
    yield from _esegui_inferenza_vlm(
        modello_selezionato,
        user_text,
        ready_status_key="vlm_ready_analisi",
        running_status_key="vlm_elaborazione",
        error_key="vlm_error_analysis",
        error_default="❌ Local analysis error: {error}",
        log_label="PyTorch inference error",
        sistema_prompt=sistema_prompt,
        immagine_pil=immagine_pil,
        include_image_in_messages=True,
        max_new_tokens=max_new_tokens,
        timeout=timeout,
    )


def affina_descrizione_immagine(descrizione_corrente, istruzioni_affinamento, sistema_prompt, modello_selezionato, immagine_pil=None, max_new_tokens=1536, timeout=None):
    from services import comfyui_manager

    if not descrizione_corrente or not descrizione_corrente.strip():
        comfyui_manager.end_generation()
        d = _ottieni_testi_vlm()
        yield d.get("vlm_refine_empty", "⚠️ No previous description to refine. Run analysis first.")
        return

    nome_reale = _normalizza_nome_modello(modello_selezionato)
    log.registra(f"Native PyTorch refinement requested ({nome_reale})...")

    template_affina = system_template("Refine Prompt.txt")
    prompt_finale = render_template(
        template_affina,
        sistema_prompt=sistema_prompt or "Follow the requested output format.",
        descrizione_corrente=descrizione_corrente,
        istruzioni_affinamento=istruzioni_affinamento,
    )

    from utils.prompt_language import english_visual_request
    sistema_prompt, prompt_finale = english_visual_request(sistema_prompt, prompt_finale)

    yield from _esegui_inferenza_vlm(
        modello_selezionato,
        prompt_finale,
        ready_status_key="vlm_ready_affinamento",
        running_status_key="vlm_affinamento",
        error_key="vlm_error_refinement",
        error_default="❌ Local refinement error: {error}",
        log_label="PyTorch refinement error",
        sistema_prompt=sistema_prompt,
        immagine_pil=immagine_pil,
        include_image_in_messages=False,
        max_new_tokens=max_new_tokens,
        timeout=timeout,
    )


def genera_prompt_video_timeline(prompt_compilato, modello_selezionato, timeout=None, preserve_content=False):
    nome_reale = _normalizza_nome_modello(modello_selezionato)
    log.registra(f"Native PyTorch director timeline generation requested ({nome_reale})...")

    yield from _esegui_inferenza_vlm(
        modello_selezionato,
        prompt_compilato,
        ready_status_key="vlm_ready_regia",
        running_status_key="vlm_regia",
        error_key="vlm_error_timeline",
        error_default="❌ Local timeline generation error: {error}",
        log_label="PyTorch timeline error",
        sistema_prompt=None,
        immagine_pil=None,
        include_image_in_messages=False,
        max_new_tokens=1536,
        timeout=timeout,
        preserve_content=preserve_content,
    )


def estrai_asset_da_prompt(prompt_testo):
    """
    Scompone un prompt di analisi visiva in 3 blocchi HYPER-SINTETICI:
    1. CHARACTER (Personaggio)
    2. OUTFIT_LOCATION (Outfit & Ambiente)
    3. ACTION (Azione)
    utilizzando il modello VLM di sessione direttamente dalla casella di testo.
    """
    from services import comfyui_manager
    d = _ottieni_testi_vlm()

    testo_valido = (prompt_testo or "").strip()
    if not testo_valido:
        yield "", "", "", d.get("msg_prompt_vuoto", "⚠️ Enter or generate a prompt before extracting assets.")
        return

    comfyui_manager.start_generation()

    s_attiva = sessione.carica_ultima_sessione()
    modello_vlm = s_attiva.get("modello_vlm") or "huihui_ai/qwen3-vl-abliterated:4b"
    nome_reale = _normalizza_nome_modello(modello_vlm)

    sys_prompt = compose_system('Extract_Catalog.txt')
    istruzione_utente = f"Visual description to analyze: '{testo_valido}'"

    yield "", "", "", d.get("msg_estrazione_in_corso", "🧠 Extracting assets with AI...")

    accumulato = ""
    try:
        for chunk in genera_prompt_immagine(None, sys_prompt, istruzione_utente, nome_reale, max_new_tokens=512):
            if getattr(comfyui_manager, "vlm_interrotto", False):
                break
            if str(chunk).lstrip().startswith(("❌", "Errore", "Error", "⚠", "⏹", "🛑")):
                comfyui_manager.end_generation()
                yield "", "", "", "❌ " + str(chunk).lstrip("❌ ")
                return
            if chunk and not isinstance(chunk, VLMStatus):
                accumulato = chunk
                yield "", "", "", d.get("msg_scomposizione_in_corso", "🧠 Separating assets...")
    except Exception as e:
        log.registra(f"VLM asset extraction error: {e}", "ERROR")
        yield "", "", "", f"❌ Error: {str(e)}"
        comfyui_manager.end_generation()
        return

    comfyui_manager.end_generation()
    if comfyui_manager.vlm_interrotto:
        yield "", "", "", d.get("batch_status_interrupted", "⏹️ Interrupted.")
        return
    if not all(re.search(r'^' + key + r':', accumulato, re.I | re.M) for key in ("CHARACTER", "OUTFIT_LOCATION", "ACTION")):
        yield "", "", "", d.get("analysis_empty_result", "❌ No valid result.")
        return
    char_desc, outfit_desc, act_desc = "", "", ""
    if accumulato:
        m_c = re.search(r'^CHARACTER:[ \t]*([^\n]*)', accumulato, re.IGNORECASE | re.MULTILINE)
        m_o = re.search(r'^OUTFIT_LOCATION:[ \t]*([^\n]*)', accumulato, re.IGNORECASE | re.MULTILINE)
        m_a = re.search(r'^ACTION:[ \t]*([^\n]*)', accumulato, re.IGNORECASE | re.MULTILINE)

        if m_c: char_desc = m_c.group(1).strip()
        if m_o: outfit_desc = m_o.group(1).strip()
        if m_a: act_desc = m_a.group(1).strip()

    msg_done = d.get("msg_asset_estratti", "✅ Assets extracted successfully! You can save them to the catalog.")
    yield char_desc, outfit_desc, act_desc, msg_done
