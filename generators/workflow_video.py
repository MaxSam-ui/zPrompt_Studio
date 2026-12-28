# generators/workflow_video.py

import json
import os
import random
import re
from core import config, log, sessione
from core.workflow_registry import ottieni_parametri_avanzati_workflow

NODO_UNET = "1"
NODO_CLIP = "2"
NODO_VAE = "3"
NODO_EMPTY_IMAGE = "4"
NODO_PROMPT = "5"
NODO_PROMPT_NEG = "6"
NODO_SAMPLER = "7"
NODO_VAE_DECODE = "8"
NODO_SAVE_VIDEO = "9"


def pulisci_tag_mismatch_ltx(prompt_testo: str) -> str:
    if not prompt_testo:
        return ""
    
    prompt_testo = re.sub(r'Stable geometry,?\s*clean edges,?\s*stable lines,?\s*no warping\.?', '', prompt_testo, flags=re.IGNORECASE)
    
    pattern_vuoti = r'\[(SPEECH|SOUNDS|VISUAL)\]\s*["\']?(?:None|none|Nessuno|nessuno|-)?["\']?\s*\[/\1\]'
    prompt_testo = re.sub(pattern_vuoti, '', prompt_testo, flags=re.IGNORECASE)
    
    prompt_testo = re.sub(r'\[SPEECH\]\s*\[/SPEECH\]', '', prompt_testo, flags=re.IGNORECASE)
    prompt_testo = re.sub(r'\[SOUNDS\]\s*\[/SOUNDS\]', '', prompt_testo, flags=re.IGNORECASE)
    
    return prompt_testo.strip()


def _applica_lora_cascata_ltx(wf, dati_lora):
    custom_lora_attivi = []
    for name, strength in dati_lora:
        if name and name not in ["-", "Nessuno", "None", "nessuno", "none"] and float(strength) > 0.0:
            nome_formattato = name.replace("/", "\\") if os.name == 'nt' else name.replace("\\", "/")
            custom_lora_attivi.append((nome_formattato, float(strength)))
            
    for extra_id in ["27_2", "27_3"]:
        if extra_id in wf:
            del wf[extra_id]
            
    base_model_source = ["21", 0] if "21" in wf else ["1", 0]

    if not custom_lora_attivi:
        if "27" in wf:
            del wf["27"]
        if "34" in wf:
            wf["34"]["inputs"]["model"] = base_model_source
        if "18" in wf and "model" in wf["18"]["inputs"]:
            wf["18"]["inputs"]["model"] = base_model_source
        if "45" in wf and "model" in wf["45"]["inputs"]:
            wf["45"]["inputs"]["model"] = base_model_source
        return

    ultimo_id = base_model_source
    for i, (name, strength) in enumerate(custom_lora_attivi):
        nodo_id = "27" if i == 0 else f"27_{i+1}"
        wf[nodo_id] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {
                "lora_name": name,
                "strength_model": strength,
                "model": ultimo_id
            },
            "_meta": {"title": f"LTX Custom LoRA {i+1}: {name}"}
        }
        ultimo_id = [nodo_id, 0]
        
    if "34" in wf:
        wf["34"]["inputs"]["model"] = ultimo_id
    if "18" in wf and "model" in wf["18"]["inputs"]:
        wf["18"]["inputs"]["model"] = ultimo_id
    if "45" in wf and "model" in wf["45"]["inputs"]:
        wf["45"]["inputs"]["model"] = ultimo_id


def _applica_lora_cascata_minimax(wf, dati_lora, profile):
    """
    Insert custom LoRA between the source and target declared by the profile.
    """
    custom_lora_attivi = []
    for name, strength in dati_lora:
        if name and name not in ["-", "Nessuno", "None", "nessuno", "none"] and float(strength) > 0.0:
            nome_formattato = name.replace("/", "\\") if os.name == 'nt' else name.replace("\\", "/")
            custom_lora_attivi.append((nome_formattato, float(strength)))

    nodes = profile['resolved_nodes']
    punto_attacco_base = [nodes['lora_source'], profile.get('lora_source_output', 0)]

    if not custom_lora_attivi:
        if nodes['lora_target'] in wf:
            wf[nodes['lora_target']]["inputs"]["model"] = punto_attacco_base
        return

    ultimo_id = punto_attacco_base
    for i, (name, strength) in enumerate(custom_lora_attivi):
        nodo_id = nodes[f'lora_{i+1}']
        wf[nodo_id] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {
                "lora_name": name,
                "strength_model": strength,
                "model": ultimo_id
            },
            "_meta": {"title": f"MiniMax Custom LoRA {i+1}: {name}"}
        }
        ultimo_id = [nodo_id, 0]

    if nodes['lora_target'] in wf:
        wf[nodes['lora_target']]["inputs"]["model"] = ultimo_id


def calcola_dimensioni_divisibili_ottimali(lato_corto_target, rapporto_target, ratio_is_w_over_h=True, multiple=32):
    if ratio_is_w_over_h:
        h_ideal = lato_corto_target
        w_ideal = int(h_ideal * rapporto_target)
    else:
        w_ideal = lato_corto_target
        h_ideal = int(w_ideal / rapporto_target)
        
    get_candidati = lambda val: [(val // multiple) * multiple - multiple, (val // multiple) * multiple, (val // multiple) * multiple + multiple]
    
    w_candidates = [c for c in get_candidati(w_ideal) if c > 0]
    h_candidates = [c for c in get_candidati(h_ideal) if c > 0]
    
    if not w_candidates: w_candidates = [768]
    if not h_candidates: h_candidates = [448]
    
    migliore_w, migliore_h = w_candidates[0], h_candidates[0]
    min_errore_ratio = float('inf')
    
    for w in w_candidates:
        for h in h_candidates:
            ratio_candidato = w / h
            errore = abs(ratio_candidato - rapporto_target)
            
            if errore < min_errore_ratio:
                min_errore_ratio = errore
                migliore_w = w
                migliore_h = h
            elif abs(errore - min_errore_ratio) < 1e-5:
                area_ideale = w_ideal * h_ideal
                area_corrente = w * h
                area_migliore = migliore_w * migliore_h
                if abs(area_corrente - area_ideale) < abs(area_migliore - area_ideale):
                    migliore_w = w
                    migliore_h = h
                
    return migliore_w, migliore_h


def calcola_parametri_temporali_e_risoluzione(v_fps, v_durata, v_risoluzione, v_rapporto, multiple=32):
    fps_int = int(v_fps)
    durata_float = float(v_durata)
    
    frame_teorici = int(durata_float * fps_int)
    
    n_blocks = round((frame_teorici - 1) / 8)
    if n_blocks < 1: 
        n_blocks = 1
    frame_totali = (n_blocks * 8) + 1
        
    lato_corto = {"256p":256,"360p":360,"480p":480,"720p":720,"1080p":1080}.get(v_risoluzione, 720)
    rapporto = {"16:9":16/9,"9:16":9/16,"4:3":4/3,"3:4":3/4,"1:1":1/1}.get(v_rapporto, 16/9)
    
    is_landscape = rapporto >= 1.0
    larghezza, altezza = calcola_dimensioni_divisibili_ottimali(lato_corto, rapporto, ratio_is_w_over_h=is_landscape, multiple=multiple)
    
    log.registra(f"Workflow Video: Dimensioni divisibili per {multiple}: {larghezza}x{altezza} (Target originale: {v_risoluzione} {v_rapporto})")
    
    return larghezza, altezza, frame_totali, fps_int


def prepara_workflow_ltx_video(
    file_path, prompt_video, lv1_n, lv1_s, lv2_n, lv2_s, lv3_n, lv3_s, 
    seed_immagine_base=None, percorso_immagine_origine=None, percorso_immagine_intermedia=None, percorso_immagine_destinazione=None,
    v_fps="24", v_durata=4.0, v_rapporto="16:9", v_risoluzione="720p",
    v_cfg=3.0, v_strength=0.90, v_compression=15, v_seed_mode="randomize",
    solo_testo_video=False
):
    with open(file_path, 'r', encoding='utf-8') as f: 
        wf = json.load(f)
    from core.workflow_profiles import prepare_profile_graph
    is_text_request = bool(solo_testo_video or not percorso_immagine_origine)
    wf, binding = prepare_profile_graph(file_path, wf, 'ltx25',
        'text_to_video' if is_text_request else 'image_to_video',
        loras=[(lv1_n,lv1_s),(lv2_n,lv2_s),(lv3_n,lv3_s)],
        first_last=bool(percorso_immagine_destinazione and not is_text_request),
        middle=bool(percorso_immagine_intermedia and not is_text_request))
        
    nodi_richiesti = [NODO_UNET, NODO_CLIP, NODO_VAE, NODO_PROMPT, NODO_PROMPT_NEG, NODO_SAMPLER, NODO_VAE_DECODE, NODO_SAVE_VIDEO]
    errori = []
    for nodo in nodi_richiesti:
        if nodo not in wf:
            errori.append(f"Nodo video mancante: {nodo}")
    if errors := errori:
        for e in errors:
            log.registra(f"Workflow validation ERROR: {e}", "ERROR")
        return None

    is_ltx25 = binding.profile['adapter'] == 'ltx25'

    p_adv = ottieni_parametri_avanzati_workflow().get("ltx_video", {})
    p_tile = p_adv.get("tiled_vae", {})
    p_fmt = p_adv.get("video_format", {})

    prefisso_stabilita = p_adv.get("stability_prefix", "")

    # 1. CFG GUIDER (1.0 per LTX-2.5 Distilled)
    if is_ltx25:
        if "18" in wf and "video_cfg" in wf["18"]["inputs"]:
            wf["18"]["inputs"]["video_cfg"] = 1.0
            wf["18"]["inputs"]["audio_cfg"] = 1.0
        if "45" in wf and "video_cfg" in wf["45"]["inputs"]:
            wf["45"]["inputs"]["video_cfg"] = 1.0
            wf["45"]["inputs"]["audio_cfg"] = 1.0
    else:
        if "18" in wf:
            if "video_cfg" in wf["18"]["inputs"]:
                wf["18"]["inputs"]["video_cfg"] = float(v_cfg)
            elif "cfg" in wf["18"]["inputs"]:
                wf["18"]["inputs"]["cfg"] = float(v_cfg)

    if "22" in wf:
        wf["22"]["inputs"]["sampler_name"] = p_adv.get("pass1_sampler", wf["22"]["inputs"]["sampler_name"])
    if "43" in wf:
        wf["43"]["inputs"]["sampler_name"] = p_adv.get("pass2_sampler", wf["43"]["inputs"]["sampler_name"])

    if "24" in wf:
        wf["24"]["inputs"]["img_compression"] = int(v_compression)

    if is_ltx25:
        if "37" in wf:
            wf["37"]["inputs"]["strength"] = max(0.0, min(1.0, float(v_strength)))
        if "40" in wf:
            wf["40"]["inputs"]["strength"] = 1.0

    # 3. SIGMAS
    if "25" in wf:
        wf["25"]["inputs"]["sigmas"] = p_adv.get("pass1_sigmas", "1.0, 0.99375, 0.9875, 0.98125, 0.975, 0.909375, 0.725, 0.421875, 0.0")

    if "44" in wf:
        wf["44"]["inputs"]["sigmas"] = p_adv.get("pass2_sigmas", "0.85, 0.7250, 0.4219, 0.0")

    # 4. DECODIFICA VAE CONTINUA
    if NODO_VAE_DECODE in wf:
        if wf[NODO_VAE_DECODE].get("class_type") == "VAEDecodeTiled":
            wf[NODO_VAE_DECODE]["inputs"]["tile_size"] = p_tile.get("tile_size", 1024)
            wf[NODO_VAE_DECODE]["inputs"]["overlap"] = p_tile.get("overlap", 32)
            wf[NODO_VAE_DECODE]["inputs"]["temporal_size"] = p_tile.get("temporal_size", 512)
            wf[NODO_VAE_DECODE]["inputs"]["temporal_overlap"] = p_tile.get("temporal_overlap", 16)

    if "17" in wf:
        wf["17"]["inputs"]["bit_depth"] = p_fmt.get("bit_depth", 8)

    # 5. RISOLUZIONE E DURATA
    larghezza, altezza, frame_totali, fps_int = calcola_parametri_temporali_e_risoluzione(v_fps, v_durata, v_risoluzione, v_rapporto, multiple=64 if is_ltx25 else 32)
    
    if "48" in wf:
        wf["48"]["inputs"]["value"] = int(larghezza)
    if "49" in wf:
        wf["49"]["inputs"]["value"] = int(altezza)

    if "12" in wf and "50" not in wf:
        wf["12"]["inputs"]["width"] = int(larghezza) // 2 if is_ltx25 else int(larghezza)
        wf["12"]["inputs"]["height"] = int(altezza) // 2 if is_ltx25 else int(altezza)

    if NODO_EMPTY_IMAGE in wf and wf[NODO_EMPTY_IMAGE].get("class_type") == "EmptyImage":
        wf[NODO_EMPTY_IMAGE]["inputs"]["width"] = int(larghezza)
        wf[NODO_EMPTY_IMAGE]["inputs"]["height"] = int(altezza)
        
    if "14" in wf:
        wf["14"]["inputs"]["value"] = int(frame_totali)
            
    if "19" in wf:
        wf["19"]["inputs"]["value"] = float(fps_int)

    # 6. PROMPT TEXT
    from utils.video_model_prompt import ltx_prompt
    prompt_video_pulito = ltx_prompt(pulisci_tag_mismatch_ltx(prompt_video.strip()))
    
    if is_ltx25:
        prompt_con_ancore = prompt_video_pulito
    else:
        if "[VISUAL]" in prompt_video_pulito:
            prompt_con_ancore = prompt_video_pulito.replace("[VISUAL]", f"[VISUAL] {prefisso_stabilita}", 1)
        else:
            prompt_con_ancore = prompt_video_pulito if prompt_video_pulito.lower().startswith(prefisso_stabilita[:30].lower()) else prefisso_stabilita + prompt_video_pulito
    
    if NODO_PROMPT in wf: 
        wf[NODO_PROMPT]["inputs"]["text"] = prompt_con_ancore
    
    from utils.prompt_templates import system_template
    prompt_negativo = system_template('Negative Prompt.txt', allow_empty=True)

    if NODO_PROMPT_NEG in wf:
        wf[NODO_PROMPT_NEG]["inputs"]["text"] = prompt_negativo
    
    # 7. SEED
    seed_val = int(seed_immagine_base) if seed_immagine_base is not None else random.randint(1000000000000, 9999999999999)
    if "15" in wf: 
        wf["15"]["inputs"]["noise_seed"] = seed_val
    if "42" in wf:
        wf["42"]["inputs"]["noise_seed"] = seed_val

    # 8. GESTIONE START FRAME + LAST FRAME CON LTXVAddGuide
    is_t2v = solo_testo_video or not percorso_immagine_origine
    if "36" in wf:
        wf["36"]["inputs"]["value"] = bool(is_t2v)

    for extra_id in ["23_2", "33_2", "23_3", "33_3", "35_batch1", "35_batch2", "35_guide_mid", "35_guide_last"]:
        if extra_id in wf:
            del wf[extra_id]

    if is_t2v:
        wf["23"] = {
            "class_type": "EmptyImage",
            "inputs": {
                "width": 512,
                "height": 512,
                "batch_size": 1,
                "color": 0
            },
            "_meta": {"title": "Empty Dummy Image (T2V)"}
        }
        if "24" in wf:
            wf["24"]["inputs"]["image"] = ["33", 0]
        if "13" in wf:
            wf["13"]["inputs"]["video_latent"] = ["37", 0]
        if "40" in wf:
            wf["40"]["inputs"]["latent"] = ["39", 0]
            wf["40"]["inputs"]["image"] = ["24", 0]
        if "41" in wf:
            wf["41"]["inputs"]["video_latent"] = ["40", 0] if "40" in wf else ["39", 0]
        if "18" in wf:
            wf["18"]["inputs"]["positive"] = ["11", 0]
            wf["18"]["inputs"]["negative"] = ["11", 1]
        if "45" in wf:
            wf["45"]["inputs"]["positive"] = ["11", 0]
            wf["45"]["inputs"]["negative"] = ["11", 1]
    else:
        if "23" in wf:
            wf["23"]["inputs"]["image"] = percorso_immagine_origine

        comfy_input_dir = os.path.join(config.COMFYUI_DIR, "ComfyUI", "input")
        
        def _esiste_in_input(p):
            if not p: return False
            return os.path.exists(p) or os.path.exists(os.path.join(comfy_input_dir, p))

        has_dest = _esiste_in_input(percorso_immagine_destinazione)
        has_mid = _esiste_in_input(percorso_immagine_intermedia)

        if "24" in wf:
            wf["24"]["inputs"]["image"] = ["33", 0]

        current_pos = ["11", 0]
        current_neg = ["11", 1]
        current_latent = ["37", 0]

        if has_dest:
            wf["23_2"] = {
                "class_type": "LoadImage",
                "inputs": {"image": percorso_immagine_destinazione},
                "_meta": {"title": "Load Last Frame Image"}
            }
            wf["33_2"] = {
                "class_type": "ResizeImageMaskNode",
                "inputs": {
                    "resize_type": "scale longer dimension",
                    "resize_type.longer_size": 1536,
                    "scale_method": "lanczos",
                    "input": ["23_2", 0]
                },
                "_meta": {"title": "Resize Last Frame"}
            }

            if has_mid:
                wf["23_3"] = {
                    "class_type": "LoadImage",
                    "inputs": {"image": percorso_immagine_intermedia},
                    "_meta": {"title": "Load Mid Frame Image"}
                }
                wf["33_3"] = {
                    "class_type": "ResizeImageMaskNode",
                    "inputs": {
                        "resize_type": "scale longer dimension",
                        "resize_type.longer_size": 1536,
                        "scale_method": "lanczos",
                        "input": ["23_3", 0]
                    },
                    "_meta": {"title": "Resize Mid Frame"}
                }

                mid_frame_index = int(frame_totali // 2)
                wf["35_guide_mid"] = {
                    "class_type": "LTXVAddGuide",
                    "inputs": {
                        "positive": current_pos,
                        "negative": current_neg,
                        "vae": ["3", 0],
                        "latent": current_latent,
                        "image": ["33_3", 0],
                        "frame_idx": mid_frame_index,
                        "strength": 0.9
                    },
                    "_meta": {"title": f"LTXV Add Guide (Mid Frame {mid_frame_index})"}
                }
                current_pos = ["35_guide_mid", 0]
                current_neg = ["35_guide_mid", 1]
                current_latent = ["35_guide_mid", 2]

            wf["35_guide_last"] = {
                "class_type": "LTXVAddGuide",
                "inputs": {
                    "positive": current_pos,
                    "negative": current_neg,
                    "vae": ["3", 0],
                    "latent": current_latent,
                    "image": ["33_2", 0],
                    "frame_idx": -1,
                    "strength": 1.0
                },
                "_meta": {"title": "LTXV Add Guide (Last Frame -1)"}
            }
            current_pos = ["35_guide_last", 0]
            current_neg = ["35_guide_last", 1]
            current_latent = ["35_guide_last", 2]

            if "13" in wf:
                wf["13"]["inputs"]["video_latent"] = current_latent
            if "18" in wf:
                wf["18"]["inputs"]["positive"] = current_pos
                wf["18"]["inputs"]["negative"] = current_neg
            if "39" in wf:
                wf["crop_story_guides"] = {
                    "class_type": "LTXVCropGuides",
                    "inputs": {
                        "positive": current_pos,
                        "negative": current_neg,
                        "latent": ["16", 0]
                    },
                    "_meta": {"title": "Remove storyboard reference frames"}
                }
                wf["39"]["inputs"]["samples"] = ["crop_story_guides", 2]
            if "45" in wf:
                wf["45"]["inputs"]["positive"] = ["11", 0]
                wf["45"]["inputs"]["negative"] = ["11", 1]

            if has_mid:
                log.registra(f"LTX-2.5: Injected Start Frame (idx 0), Mid Frame (idx {frame_totali // 2}) and Last Frame (idx -1) via LTXVAddGuide keyframe conditioning.")
            else:
                log.registra(f"LTX-2.5: Injected Start Frame (idx 0) and Last Frame (idx -1) via LTXVAddGuide keyframe conditioning.")
        else:
            if "13" in wf:
                wf["13"]["inputs"]["video_latent"] = ["37", 0]
            if "18" in wf:
                wf["18"]["inputs"]["positive"] = ["11", 0]
                wf["18"]["inputs"]["negative"] = ["11", 1]
            if "45" in wf:
                wf["45"]["inputs"]["positive"] = ["11", 0]
                wf["45"]["inputs"]["negative"] = ["11", 1]

        if "40" in wf:
            wf["40"]["inputs"]["latent"] = ["39", 0]
            wf["40"]["inputs"]["image"] = ["24", 0]
            wf["40"]["inputs"]["strength"] = 1.0
        if "41" in wf:
            wf["41"]["inputs"]["video_latent"] = ["40", 0] if "40" in wf else ["39", 0]

    # Apply temporal guides at refinement resolution too, then remove their
    # appended latent frames before video decoding. Audio stays separate.
    if is_ltx25 and not is_t2v and "35_guide_last" in wf:
        pos, neg, latent = ["11", 0], ["11", 1], ["40", 0]
        for original in ("35_guide_mid", "35_guide_last"):
            if original not in wf:
                continue
            guide_id = original + "_pass2"
            inputs = dict(wf[original]["inputs"])
            inputs.update(positive=pos, negative=neg, latent=latent)
            wf[guide_id] = {"class_type": "LTXVAddGuide", "inputs": inputs}
            pos, neg, latent = [guide_id, 0], [guide_id, 1], [guide_id, 2]
        wf["41"]["inputs"]["video_latent"] = latent
        wf["45"]["inputs"].update(positive=pos, negative=neg)
        wf["crop_story_guides_pass2"] = {
            "class_type": "LTXVCropGuides",
            "inputs": {"positive": pos, "negative": neg, "latent": ["47", 0]}}
        wf["8"]["inputs"]["samples"] = ["crop_story_guides_pass2", 2]

    _applica_lora_cascata_ltx(wf, [(lv1_n, lv1_s), (lv2_n, lv2_s), (lv3_n, lv3_s)])

    return binding.finish(wf)


def valida_denoise_minimax(denoise):
    """Mantiene compatibilità con controlli di preflight."""
    try:
        value = float(denoise)
        if value == 1:
            return value
    except (TypeError, ValueError):
        pass
    from core import lingua
    lang = sessione.carica_ultima_sessione().get("lingua_selezionata", "IT")
    dl = lingua.ottieni_dizionario_lingua(lang)
    raise ValueError("MiniMax H3: Denoise deve essere 1 (generazione completa)." if lang == "IT" else
                     "MiniMax H3: Denoise must be 1 (full generation).")


def prepara_workflow_minimax_h3(
    file_path, prompt_video, lv1_n="-", lv1_s=1.0, lv2_n="-", lv2_s=1.0, lv3_n="-", lv3_s=1.0,
    seed_immagine_base=None, percorso_immagine_origine=None, percorso_immagine_intermedia=None, percorso_immagine_destinazione=None,
    v_fps="24", v_durata=5.0, v_rapporto="16:9", v_risoluzione="720p",
    v_cfg=3.0, v_strength=1.0, v_compression=15, v_seed_mode="randomize",
    solo_testo_video=False,
    steps=20, denoise=1.0, scheduler="simple"
):
    """
    Prepara il workflow MiniMax H3 Singularity v1.3 (Ref2VA SolSage 2-Stage 15+5 / Dual-Clock).
    """
    with open(file_path, 'r', encoding='utf-8') as f:
        wf = json.load(f)

    if float(denoise) != 1.0:
        raise ValueError("MiniMax Dual-Clock supports full generation only: denoise must be 1.")

    p_adv = ottieni_parametri_avanzati_workflow().get("minimax_h3", {})
    p_fmt = p_adv.get("video_format", {})
    from core.workflow_profiles import load_minimax_profile, validate_minimax_request, validate_profile_output
    profile = load_minimax_profile(file_path, wf)
    nodes = profile['resolved_nodes']
    log.registra(f"MiniMax workflow profile: {profile['loaded_from']} ({profile['image_mode']})")

    # 1. Impostazione Prompt di Regia (nodo 263 di tipo Text)
    from utils.video_model_prompt import minimax_payload, minimax_format

    # 2. Impostazione Durata (nodo 259 - PrimitiveFloat)
    durata_float = float(v_durata)
    if nodes['duration'] in wf:
        wf[nodes['duration']]["inputs"]["value"] = durata_float

    # 3. Sampler / Scheduler (Dual-Clock o SolSage 2-Stage 15+5)
    is_solsage = profile.get('adapter') == 'minimax_solsage_2stage'
    if is_solsage:
        total_steps = max(2, int(steps))
        if nodes['steps'] in wf:
            wf[nodes['steps']]["inputs"]["value"] = total_steps
        if nodes['sampler'] in wf:
            wf[nodes['sampler']]["inputs"]["scheduler"] = str(scheduler)
        if nodes['split_sigmas'] in wf:
            ratio = 0.67 if total_steps <= 12 else 0.75
            wf[nodes['split_sigmas']]["inputs"]["step"] = max(1, min(total_steps - 1, int(round(total_steps * ratio))))
    elif nodes['sampler'] in wf:
        wf[nodes['sampler']]["inputs"]["steps"] = int(steps)
        wf[nodes['sampler']]["inputs"]["scheduler"] = str(scheduler)
        if "sampler_name" in p_adv:
            wf[nodes['sampler']]["inputs"]["sampler_name"] = p_adv["sampler_name"]
        if "shift_video" in p_adv:
            wf[nodes['sampler']]["inputs"]["shift_video"] = p_adv["shift_video"]
        if "shift_audio" in p_adv:
            wf[nodes['sampler']]["inputs"]["shift_audio"] = p_adv["shift_audio"]

    # 4. Impostazione Seed
    seed_val = int(seed_immagine_base) if seed_immagine_base is not None else random.randint(1000000000000, 9999999999999)
    if nodes['seed'] in wf:
        wf[nodes['seed']]["inputs"]["noise_seed"] = seed_val

    # 5. Dimensioni & Aspect Ratio
    lato_corto = {"256p": 256, "360p": 360, "480p": 480, "720p": 720, "1080p": 1080}.get(v_risoluzione, 720)
    rapporto = {"16:9": 16/9, "9:16": 9/16, "4:3": 4/3, "3:4": 3/4, "1:1": 1/1}.get(v_rapporto, 16/9)
    is_landscape = rapporto >= 1.0
    if is_solsage and nodes.get('upscaler') in wf:
        up_scale = float(wf[nodes['upscaler']]["inputs"].get("mode.scale", 2.0) or 2.0)
        stage1_short = max(64, int(round(lato_corto / up_scale)))
        larghezza, altezza = calcola_dimensioni_divisibili_ottimali(stage1_short, rapporto, ratio_is_w_over_h=is_landscape, multiple=32)
    else:
        larghezza, altezza = calcola_dimensioni_divisibili_ottimali(lato_corto, rapporto, ratio_is_w_over_h=is_landscape, multiple=24)

    if nodes['conditioning'] in wf:
        old_dim_nodes = set()
        for dim_key in ("width", "height"):
            old_dim = wf[nodes['conditioning']]["inputs"].get(dim_key)
            if isinstance(old_dim, list) and len(old_dim) == 2 and isinstance(old_dim[0], str):
                old_dim_nodes.add(old_dim[0])
        wf[nodes['conditioning']]["inputs"]["width"] = int(larghezza)
        wf[nodes['conditioning']]["inputs"]["height"] = int(altezza)
        for d_nid in old_dim_nodes:
            if d_nid in wf and wf[d_nid].get("class_type") == "ResolutionSelector":
                still_used = any(
                    isinstance(v, list) and len(v) == 2 and v[0] == d_nid
                    for k_o, n_o in wf.items()
                    if k_o != d_nid and isinstance(n_o.get("inputs"), dict)
                    for v in n_o["inputs"].values()
                )
                if not still_used:
                    wf.pop(d_nid, None)

    # 6. Gestione Immagini di Riferimento (nodo 51 e nodo 265)
    comfy_input_dir = os.path.join(config.COMFYUI_DIR, "ComfyUI", "input")
    def _verifica_immagine_presente(percorso):
        if not percorso:
            return False
        return os.path.exists(percorso) or os.path.exists(os.path.join(comfy_input_dir, percorso))

    has_ref_img = _verifica_immagine_presente(percorso_immagine_origine)
    has_last_img = _verifica_immagine_presente(percorso_immagine_destinazione)
    if not solo_testo_video and percorso_immagine_origine and not has_ref_img:
        raise ValueError("MiniMax: reference image not found; refusing to switch silently to text-only.")
    if not solo_testo_video and percorso_immagine_destinazione and not has_last_img:
        raise ValueError("MiniMax: final reference image not found.")

    has_lora = any(name and str(name).lower() not in ('-', 'none', 'nessuno') and float(strength) > 0
                   for name, strength in ((lv1_n, lv1_s), (lv2_n, lv2_s), (lv3_n, lv3_s)))
    validate_minimax_request(profile, solo_testo_video, has_ref_img, has_last_img,
                             bool(percorso_immagine_intermedia), has_lora)
    if percorso_immagine_intermedia and not solo_testo_video and not has_ref_img:
        raise ValueError('MiniMax: an intermediate image requires a starting image.')

    # Rebuild all reference slots from the current request, including workflows
    # saved with more than two references.
    old_ref_loaders = set()
    for key in list(wf[nodes['conditioning']]["inputs"]):
        if key.startswith("ref_images."):
            old_val = wf[nodes['conditioning']]["inputs"].pop(key)
            if isinstance(old_val, list) and len(old_val) == 2 and isinstance(old_val[0], str) and old_val[0] != nodes['first_image']:
                old_ref_loaders.add(old_val[0])
    for ref_nid in old_ref_loaders:
        if ref_nid in wf and wf[ref_nid].get("class_type") == "LoadImage":
            still_used = any(
                isinstance(v, list) and len(v) == 2 and v[0] == ref_nid
                for k_o, n_o in wf.items()
                if k_o != ref_nid and isinstance(n_o.get("inputs"), dict)
                for v in n_o["inputs"].values()
            )
            if not still_used:
                wf.pop(ref_nid, None)

    # Pulizia preventiva slot aggiuntivi
    for extra_id in [nodes['last_image'], nodes['middle_image']]:
        if extra_id in wf:
            del wf[extra_id]

    if solo_testo_video or not (has_ref_img or has_last_img):
        # Modalità Text-to-Video: rimuove il dizionario di riferimento da 265
        if nodes['conditioning'] in wf:
            wf[nodes['conditioning']]["inputs"].pop("ref_images.ref_image_0", None)
            wf[nodes['conditioning']]["inputs"].pop("ref_images.ref_image_1", None)
        if nodes['first_image'] in wf:
            del wf[nodes['first_image']]
        log.registra("MiniMax H3 Singularity: T2V mode active (no reference image connected).")
    else:
        # Modalità Reference-to-Video
        first_reference = percorso_immagine_origine if has_ref_img else percorso_immagine_destinazione
        wf[nodes['first_image']] = {"class_type": "LoadImage", "inputs": {"image": first_reference}}
        if nodes['conditioning'] in wf:
            wf[nodes['conditioning']]["inputs"]["ref_images.ref_image_0"] = [nodes['first_image'], 0]

        if has_ref_img and has_last_img and percorso_immagine_destinazione != percorso_immagine_origine:
            wf[nodes['last_image']] = {
                "class_type": "LoadImage",
                "inputs": {"image": percorso_immagine_destinazione},
                "_meta": {"title": "Load Second Reference Image"}
            }
            if nodes['conditioning'] in wf:
                wf[nodes['conditioning']]["inputs"]["ref_images.ref_image_1"] = [nodes['last_image'], 0]
                log.registra(f"MiniMax H3 Singularity: Connessa seconda immagine di riferimento ({percorso_immagine_destinazione}).")

    if has_ref_img and not solo_testo_video and percorso_immagine_intermedia:
        if not _verifica_immagine_presente(percorso_immagine_intermedia):
            raise ValueError("MiniMax: intermediate reference image not found.")
        # Keep first/final reference numbering stable; append the storyboard's
        # intermediate reference rather than silently ignoring it.
        slot = 2 if nodes['last_image'] in wf else 1
        wf[nodes['middle_image']] = {"class_type": "LoadImage", "inputs": {"image": percorso_immagine_intermedia}}
        wf[nodes['conditioning']]["inputs"][f"ref_images.ref_image_{slot}"] = [nodes['middle_image'], 0]

    use_keyframes = profile['image_mode'] == 'native_keyframes'
    frames = max(5, round(durata_float * 24))
    frames += (5 - frames % 17) % 17

    if use_keyframes and not solo_testo_video and (has_ref_img or has_last_img):
        source = wf[nodes['conditioning']]["inputs"]
        inputs = {key: source[key] for key in ("prompt", "clip", "vae", "width", "height", "length")}
        # The native keyframe node uses a 32-pixel canvas grid.
        for axis in ("width", "height"):
            inputs[axis] = max(32, round(inputs[axis] / 32) * 32)
        if has_ref_img:
            inputs["first_frame"] = [nodes['first_image'], 0]
        if has_last_img:
            wf[nodes['last_image']] = {"class_type": "LoadImage", "inputs": {"image": percorso_immagine_destinazione}}
            inputs["last_frame"] = [nodes['last_image'], 0]
        wf[nodes['conditioning']] = {"class_type": "MiniMaxH3ImageToVideo", "inputs": inputs}
        if nodes['middle_image'] in wf:
            wf[nodes['middle_guide']] = {"class_type": "MiniMaxH3AddGuide", "inputs": {
                "positive": [nodes['conditioning'], 0], "latent": [nodes['conditioning'], 1], "vae": inputs["vae"],
                "image": [nodes['middle_image'], 0], "frame_idx": (frames - 1) // 2}}
            wf[nodes['guider']]["inputs"]["conditioning"] = [nodes['middle_guide'], 0]
            if is_solsage and nodes.get('guider_stage2') in wf and nodes.get('concat_stage2') in wf:
                wf[nodes['middle_guide_stage2']] = {"class_type": "MiniMaxH3AddGuide", "inputs": {
                    "positive": [nodes['conditioning'], 0], "latent": [nodes['concat_stage2'], 0], "vae": inputs["vae"],
                    "image": [nodes['middle_image'], 0], "frame_idx": (frames - 1) // 2}}
                wf[nodes['guider_stage2']]["inputs"]["conditioning"] = [nodes['middle_guide_stage2'], 0]
        log.registra("MiniMax: native first/last keyframe conditioning enabled.")
    elif not use_keyframes and not solo_testo_video and (has_ref_img or has_last_img) and profile.get('lock_keyframes', is_solsage):
        # Modalità Ref2VA SolSage (Auto_Scene): mantiene MiniMaxH3ReferenceToVideo (con audio_vae)
        # e ancora i frame selezionati (First idx 0, Middle, Last idx -1) tramite MiniMaxH3AddGuide su Stage 1 e Stage 2.
        vae_link = wf[nodes['conditioning']]["inputs"].get("vae")
        guide_specs = []
        if has_ref_img:
            guide_specs.append(('first_guide', 'first_guide_stage2', [nodes['first_image'], 0], 0))
        if nodes['middle_image'] in wf:
            guide_specs.append(('middle_guide', 'middle_guide_stage2', [nodes['middle_image'], 0], (frames - 1) // 2))
        if has_last_img and (not has_ref_img or nodes['last_image'] in wf):
            last_node = nodes['last_image'] if nodes['last_image'] in wf else nodes['first_image']
            guide_specs.append(('last_guide', 'last_guide_stage2', [last_node, 0], -1))

        if guide_specs and vae_link and nodes['guider'] in wf:
            pos_s1 = wf[nodes['guider']]["inputs"]["conditioning"]
            lat_s1 = [nodes['conditioning'], 1]
            for role_s1, _, img_link, f_idx in guide_specs:
                gid = nodes[role_s1]
                wf[gid] = {
                    "class_type": "MiniMaxH3AddGuide",
                    "inputs": {
                        "positive": pos_s1,
                        "latent": lat_s1,
                        "vae": vae_link,
                        "image": img_link,
                        "frame_idx": f_idx,
                    },
                }
                pos_s1 = [gid, 0]
            wf[nodes['guider']]["inputs"]["conditioning"] = pos_s1

            if is_solsage and nodes.get('guider_stage2') in wf and nodes.get('concat_stage2') in wf:
                pos_s2 = wf[nodes['guider_stage2']]["inputs"]["conditioning"]
                lat_s2 = [nodes['concat_stage2'], 0]
                for _, role_s2, img_link, f_idx in guide_specs:
                    gid2 = nodes[role_s2]
                    wf[gid2] = {
                        "class_type": "MiniMaxH3AddGuide",
                        "inputs": {
                            "positive": pos_s2,
                            "latent": lat_s2,
                            "vae": vae_link,
                            "image": img_link,
                            "frame_idx": f_idx,
                        },
                    }
                    pos_s2 = [gid2, 0]
                wf[nodes['guider_stage2']]["inputs"]["conditioning"] = pos_s2
            log.registra("MiniMax H3 SolSage: Ref2VA + MiniMaxH3AddGuide frame locking active on Stage 1 & Stage 2.")

    prompt_text_key = 'value' if 'value' in wf[nodes['prompt']]['inputs'] else 'text'
    wf[nodes['prompt']]['inputs'][prompt_text_key] = minimax_payload(
        prompt_video.strip(), format=minimax_format(profile), duration=durata_float,
        first=bool(has_ref_img and not solo_testo_video),
        last=bool(has_last_img and not solo_testo_video and
                  (use_keyframes or not has_ref_img or nodes['last_image'] in wf)),
        middle=bool(nodes['middle_image'] in wf and not solo_testo_video))

    # Bypass opzionale nodi post-processing Orion4D (se presenti in workflow custom importati)
    for filter_cls, flag_key in (("Orion4D_FXMax_Clarity", "bypass_clarity"), ("Orion4D_FXMax_DCTLToneMapper", "bypass_tonemap")):
        if not p_adv.get(flag_key, True):
            continue
        for fid in [k for k, n in wf.items() if isinstance(n, dict) and n.get("class_type") == filter_cls]:
            src_img = wf[fid].get("inputs", {}).get("image")
            if src_img:
                for n_data in wf.values():
                    if isinstance(n_data.get("inputs"), dict):
                        for k_in, v_in in list(n_data["inputs"].items()):
                            if v_in == [fid, 0]:
                                n_data["inputs"][k_in] = src_img
            wf.pop(fid, None)

    # 7. Formato Video Output (CreateVideo o VHS_VideoCombine)
    if is_solsage and nodes.get('video_combine') in wf:
        wf[nodes['video_combine']]["inputs"]["fps"] = 24
    elif nodes['output'] in wf:
        wf[nodes['output']]["inputs"]["frame_rate"] = 24
        if "crf" in p_fmt:
            wf[nodes['output']]["inputs"]["crf"] = p_fmt["crf"]
        if "pix_fmt" in p_fmt:
            wf[nodes['output']]["inputs"]["pix_fmt"] = p_fmt["pix_fmt"]

    # 8. Concatenazione LoRA
    _applica_lora_cascata_minimax(wf, [(lv1_n, lv1_s), (lv2_n, lv2_s), (lv3_n, lv3_s)], profile)
    validate_profile_output(wf, profile)

    return wf
