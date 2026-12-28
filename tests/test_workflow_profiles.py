"""Exercise the real MiniMax graph builder without ComfyUI or GPU sampling."""
import copy
import importlib.util
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def module_at(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class WorkflowProfilesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.path = self.folder/'example.json'
        self.graph = json.loads((ROOT/'workflows/minimax_h3_api.json').read_text(encoding='utf-8'))
        self.profile = json.loads((ROOT/'workflows/minimax_h3_api.profile.json').read_text(encoding='utf-8'))
        self.profiles = module_at('tested_profiles', ROOT/'core/workflow_profiles.py')
        core = types.ModuleType('core')
        core.config = types.SimpleNamespace(COMFYUI_DIR=str(self.folder), SUGGESTION_SYSTEM_DIR=str(ROOT/'suggestions/system'))
        core.log = types.SimpleNamespace(registra=lambda *args: None)
        core.sessione = types.SimpleNamespace()
        with patch.dict(sys.modules, {'core': core}):
            templates = module_at('tested_prompt_templates', ROOT/'utils/prompt_templates.py')
        prompts = module_at('tested_video_prompts', ROOT/'utils/video_model_prompt.py')
        self.patch = patch.dict(sys.modules, {
            'core': core,
            'core.workflow_profiles': self.profiles,
            'core.workflow_registry': types.SimpleNamespace(ottieni_parametri_avanzati_workflow=lambda: {}),
            'utils.video_model_prompt': prompts,
            'utils.prompt_templates': templates,
        })
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.adapter = module_at('tested_workflow_video', ROOT/'generators/workflow_video.py')
        self.images = []
        for name in ('first.png', 'last.png', 'middle.png'):
            image = self.folder/name
            image.touch()
            self.images.append(str(image))
        self.save()

    def save(self):
        self.path.write_text(json.dumps(self.graph), encoding='utf-8')
        self.profiles.profile_path(self.path).write_text(json.dumps(self.profile), encoding='utf-8')

    def build(self, **kwargs):
        return self.adapter.prepara_workflow_minimax_h3(str(self.path), 'A woman walks. Audio: wind.', seed_immagine_base=42, **kwargs)

    def test_modes_and_references(self):
        cond_id = self.profile['nodes']['conditioning']['id']
        for mode in ('references', 'native_keyframes'):
            self.profile['image_mode'] = mode
            self.save()
            for first, last, middle in ((False, False, False), (True, False, False), (True, True, False), (True, True, True), (False, True, False)):
                with self.subTest(mode=mode, first=first, last=last, middle=middle):
                    graph = self.build(percorso_immagine_origine=self.images[0] if first else None,
                                       percorso_immagine_destinazione=self.images[1] if last else None,
                                       percorso_immagine_intermedia=self.images[2] if middle else None)
                    node = graph[cond_id]
                    native = mode == 'native_keyframes' and (first or last)
                    self.assertEqual(node['class_type'], 'MiniMaxH3ImageToVideo' if native else 'MiniMaxH3ReferenceToVideo')
                    if native:
                        self.assertEqual('first_frame' in node['inputs'], first)
                        self.assertEqual('last_frame' in node['inputs'], last)
                    else:
                        refs = [k for k in node['inputs'] if k.startswith('ref_images.')]
                        self.assertEqual(len(refs), int(first)+int(last)+int(middle))
        graph = self.build(solo_testo_video=True, percorso_immagine_origine=self.images[0], percorso_immagine_destinazione=self.images[1])
        self.assertFalse(any(k.startswith('ref_images.') for k in graph[cond_id]['inputs']))

    def test_real_prompt_payload_matches_profile_and_keyframes(self):
        prompt_id = self.profile['nodes']['prompt']['id']
        cond_id = self.profile['nodes']['conditioning']['id']
        prompt_key = 'value' if 'value' in self.graph[prompt_id]['inputs'] else 'text'
        # Default shipped SolSage profile uses 'references' mode + AddGuide frame locking.
        graph=self.build(percorso_immagine_origine=self.images[0],percorso_immagine_destinazione=self.images[1],percorso_immagine_intermedia=self.images[2],v_durata=10)
        text=graph[prompt_id]['inputs'][prompt_key]
        self.assertIn('subject_definitions:',text)
        self.assertIn('<Picture 3>: intermediate scene state',text)
        self.assertEqual(graph[cond_id]['class_type'], 'MiniMaxH3ReferenceToVideo')
        self.assertIn('audio_vae', graph[cond_id]['inputs'])
        self.assertEqual(len([k for k in graph[cond_id]['inputs'] if k.startswith('ref_images.')]),3)
        # Switch to native_keyframes mode and verify base format payload.
        self.profile['image_mode']='native_keyframes';self.save()
        graph=self.build(percorso_immagine_origine=self.images[0],percorso_immagine_destinazione=self.images[1],v_durata=10)
        text=graph[prompt_id]['inputs'][prompt_key]
        self.assertIn('10.00-second',text)
        self.assertIn('integrated_multimodal_description:',text)
        self.assertNotIn('subject_definitions:',text)

    def test_duplicate_reference_does_not_create_a_phantom_picture(self):
        prompt_id = self.profile['nodes']['prompt']['id']
        cond_id = self.profile['nodes']['conditioning']['id']
        prompt_key = 'value' if 'value' in self.graph[prompt_id]['inputs'] else 'text'
        self.profile['image_mode']='references';self.save()
        graph=self.build(percorso_immagine_origine=self.images[0],percorso_immagine_destinazione=self.images[0])
        self.assertNotIn('<Picture 2>',graph[prompt_id]['inputs'][prompt_key])
        self.assertEqual(len([k for k in graph[cond_id]['inputs'] if k.startswith('ref_images.')]),1)

    def test_renumbered_graph_produces_equivalent_result_with_lora(self):
        args = dict(percorso_immagine_origine=self.images[0], percorso_immagine_destinazione=self.images[1], percorso_immagine_intermedia=self.images[2], lv1_n='example.safetensors', lv1_s=0.7)
        original = self.build(**args)
        mapping = {k: 'renumbered_'+k for k in self.graph}
        def rename(graph, mapping):
            result = {}
            for key, node in copy.deepcopy(graph).items():
                for name, value in node['inputs'].items():
                    if isinstance(value, list) and len(value) == 2 and isinstance(value[0], str):
                        node['inputs'][name] = [mapping.get(value[0], value[0]), value[1]]
                result[mapping.get(key, key)] = node
            return result
        self.graph = rename(self.graph, mapping)
        for spec in self.profile['nodes'].values(): spec['id'] = mapping[spec['id']]
        self.save()
        changed = self.build(**args)
        self.assertEqual(rename(changed, {v:k for k,v in mapping.items()}), original)

    def test_checkpoint_name_does_not_choose_image_mode(self):
        cond_id = self.profile['nodes']['conditioning']['id']
        lora_src_id = self.profile['nodes']['lora_source']['id']
        self.profile['image_mode'] = 'references'
        self.graph[lora_src_id]['inputs']['unet_name'] = 'some_fl2va_name.safetensors'
        self.save()
        self.assertEqual(self.build(percorso_immagine_origine=self.images[0])[cond_id]['class_type'], 'MiniMaxH3ReferenceToVideo')

    def test_capability_and_connection_failures(self):
        prompt_id = self.profile['nodes']['prompt']['id']
        cond_id = self.profile['nodes']['conditioning']['id']
        orig_class = self.graph[prompt_id]['class_type']
        self.profile['capabilities']['custom_lora'] = False
        self.save()
        with self.assertRaisesRegex(ValueError, 'custom LoRA'): self.build(lv1_n='test.safetensors')
        self.graph[prompt_id]['class_type'] = 'UnexpectedNode'
        self.save()
        with self.assertRaisesRegex(ValueError, 'Profile prompt'): self.build()
        self.graph[prompt_id]['class_type'] = orig_class
        self.graph[cond_id]['inputs']['prompt'] = 'Disconnected prompt'
        self.save()
        with self.assertRaisesRegex(ValueError, 'disconnected'): self.build()

    def test_override_and_generated_id_collision(self):
        cond_id = self.profile['nodes']['conditioning']['id']
        folder = self.folder/'custom'
        folder.mkdir()
        custom = copy.deepcopy(self.profile)
        custom['image_mode'] = 'references'
        (folder/self.profiles.profile_path(self.path).name).write_text(json.dumps(custom))
        self.graph['studio_last_image'] = {'class_type':'Text', 'inputs':{'text':'Keep me'}}
        self.save()
        result = self.build(percorso_immagine_origine=self.images[0], percorso_immagine_destinazione=self.images[1])
        self.assertEqual(result['studio_last_image']['inputs']['text'], 'Keep me')
        self.assertEqual(result[cond_id]['class_type'], 'MiniMaxH3ReferenceToVideo')

    def test_missing_or_inconsistent_profile_fails_without_changing_workflow(self):
        before = self.path.read_bytes()
        self.profiles.profile_path(self.path).unlink()
        with self.assertRaisesRegex(ValueError, 'Cannot read workflow profile'): self.build()
        self.assertEqual(self.path.read_bytes(), before)
        self.profile['capabilities']['reference_images'] = False
        self.save()
        with self.assertRaisesRegex(ValueError, 'conflicts'): self.build()
        self.profile['capabilities']['reference_images'] = True
        self.profile['nodes']['duration']['id'] = self.profile['nodes']['seed']['id']
        self.save()
        with self.assertRaises(ValueError): self.build()

    def test_shipped_profile_can_be_checked_without_sampling(self):
        profile = self.profiles.load_minimax_profile(self.path, self.graph)
        self.profiles.validate_profile_output(self.graph, profile)
        self.graph['125']['inputs']['noise'] = ['does_not_exist', 0]
        self.save()
        with self.assertRaisesRegex(ValueError, 'Broken workflow link'): self.build()

    def test_solsage_2stage_steps_split_half_res_and_stage2_middle_guide(self):
        graph = self.build(
            percorso_immagine_origine=self.images[0],
            percorso_immagine_destinazione=self.images[1],
            percorso_immagine_intermedia=self.images[2],
            v_risoluzione='720p',
            v_rapporto='16:9',
            steps=20,
            scheduler='simple',
        )
        self.assertEqual(graph['127']['inputs']['unet_name'], 'MiniMax\\Sulphur3_10ErosMax_SingularityV2_TriPRISM_TurboFusion_realism_pruned_w6a8_g32.safetensors')
        self.assertEqual(graph['119']['inputs']['vae_name'], 'minimax_h3_video_vae_fp16.safetensors')
        # Stage 1 uses SolAttnMiniMax ("192"); Stage 2 uses MiniMaxH3SigmaShift ("201") after Dense SageAttention ("181").
        self.assertEqual(graph['126']['inputs']['model'], ['192', 0])
        self.assertEqual(graph['192']['inputs']['model'], ['201', 0])
        self.assertEqual(graph['188']['inputs']['model'], ['201', 0])
        self.assertEqual(graph['201']['class_type'], 'MiniMaxH3SigmaShift')
        self.assertEqual(graph['143']['inputs']['value'], 20)
        self.assertEqual(graph['184']['inputs']['step'], 15)
        self.assertEqual(graph['124']['inputs']['scheduler'], 'simple')
        # Verify adaptive 0.67 ratio for <=12 steps (10 -> 7+3).
        graph_10 = self.build(
            percorso_immagine_origine=self.images[0],
            v_risoluzione='720p',
            v_rapporto='16:9',
            steps=10,
            scheduler='simple',
        )
        self.assertEqual(graph_10['143']['inputs']['value'], 10)
        self.assertEqual(graph_10['184']['inputs']['step'], 7)
        # Stage 1 runs at half resolution (multiple of 32) before 2x latent upscale.
        self.assertEqual(graph['136']['inputs']['width'] % 32, 0)
        self.assertEqual(graph['136']['inputs']['height'] % 32, 0)
        self.assertEqual(graph['136']['inputs']['width'], 672)
        self.assertEqual(graph['136']['inputs']['height'], 384)
        # VHS_VideoCombine receives pure VAEDecode output directly (Orion4D filters bypassed) with CRF 14.
        self.assertEqual(graph['92']['class_type'], 'VHS_VideoCombine')
        self.assertEqual(graph['92']['inputs']['images'], ['122', 0])
        self.assertEqual(graph['92']['inputs']['crf'], 14)
        # Both Stage 1 and Stage 2 guiders chain First (idx 0) -> Middle -> Last (idx -1) guides.
        self.assertEqual(graph['studio_first_guide']['inputs']['frame_idx'], 0)
        self.assertEqual(graph['studio_middle_guide']['inputs']['positive'], ['studio_first_guide', 0])
        self.assertEqual(graph['studio_last_guide']['inputs']['positive'], ['studio_middle_guide', 0])
        self.assertEqual(graph['studio_last_guide']['inputs']['frame_idx'], -1)
        self.assertEqual(graph['126']['inputs']['conditioning'], ['studio_last_guide', 0])
        self.assertEqual(graph['188']['inputs']['conditioning'], ['studio_last_guide_stage2', 0])
        self.assertEqual(graph['studio_first_guide_stage2']['inputs']['latent'], ['187', 0])
        self.assertEqual(graph['studio_middle_guide_stage2']['inputs']['latent'], ['187', 0])
        self.assertEqual(graph['studio_last_guide_stage2']['inputs']['latent'], ['187', 0])


if __name__ == '__main__':
    unittest.main()
