"""CitronNet (3rd Citrus AI Model) — Native-Vector Autoregressive Interior Layout Transformer.

Architecture (~7.7M params / ~31 MB fp32):
- Boundary Vector Encoder (4-layer Pre-Norm TransformerEncoder):
    Consumes exact float32 room boundary tokens (walls, windows/bay-windows, doors/openings)
    plus global room geometry & semantic category token. Zero rasterization.
- Autoregressive Furniture Decoder (6-layer Causal Pre-Norm TransformerDecoder):
    Cross-attends to room boundary memory and generates furniture items in architectural
    anchor-first order (bed/sofa/counter -> wardrobe/tv/table -> nightstand/chair/sink).
- Factorized Multi-Modal Categorical Heads (ATISS-style conditional chain):
    p(c_t, x_t, y_t, w_t, d_t, θ_t | history, room)
      = p(c_t | h_t)
      · p(x_t, y_t | h_t, c_t)           [128-bin x, 128-bin y]
      · p(w_t, d_t | h_t, c_t, x_t, y_t) [64-bin w, 64-bin d]
      · p(θ_t | h_t, c_t, x_t, y_t, w_t, d_t) [16-bin orientation]
"""

from __future__ import annotations

import math
from typing import Dict, List, Optional, Tuple

import torch
import torch.nn as nn
import torch.nn.functional as F

from citron.taxonomy import (
    BOS_TOKEN,
    BOUNDARY_DIM,
    END_TOKEN,
    FURN_CONT_DIM,
    MAX_FURN_ITEMS,
    NUM_FURN_TYPES,
    NUM_ROOM_CATS,
    ORI_BINS,
    OUT_CLS_SIZE,
    POS_BINS,
    ROOM_GLOBAL_DIM,
    SIZE_BINS,
    VOCAB_SIZE,
    dequantize_angle,
    dequantize_pos,
    dequantize_size,
    quantize_angle,
    quantize_pos,
    quantize_size,
)


def _sample_top_p(logits: torch.Tensor, temperature: float = 0.85, top_p: float = 0.90) -> int:
    """Nucleus (top-p) sampling from 1D logits tensor."""
    if temperature <= 1e-4:
        return int(logits.argmax().item())
    probs = F.softmax(logits / temperature, dim=-1)
    sorted_probs, sorted_idx = torch.sort(probs, descending=True)
    cum = torch.cumsum(sorted_probs, dim=-1)
    # Keep at least 1 token
    mask = cum - sorted_probs > top_p
    sorted_probs = sorted_probs.masked_fill(mask, 0.0)
    s = sorted_probs.sum()
    if s <= 0:
        return int(sorted_idx[0].item())
    sorted_probs = sorted_probs / s
    pick = torch.multinomial(sorted_probs, 1).item()
    return int(sorted_idx[pick].item())


def _pick(logits: torch.Tensor, temperature: float, top_p: float, draw: torch.Tensor) -> torch.Tensor:
    """Nucleus sampling of a whole batch, (B, K) logits with one uniform draw per row -> (B,)."""
    probs, order = torch.sort(F.softmax(logits / temperature, dim=-1), descending=True)
    before = torch.cumsum(probs, dim=-1) - probs
    probs = probs.masked_fill(before > top_p, 0.0)
    cum = torch.cumsum(probs, dim=-1)
    at = (cum < draw[:, None] * cum[:, -1:]).sum(dim=-1).clamp(max=logits.shape[-1] - 1)
    return order.gather(1, at[:, None])[:, 0]


class CitronNet(nn.Module):
    def __init__(
        self,
        d_model: int = 256,
        n_heads: int = 8,
        enc_layers: int = 4,
        dec_layers: int = 6,
        d_ff: int = 1024,
        dropout: float = 0.10,
    ) -> None:
        super().__init__()
        self.d_model = d_model
        self.n_heads = n_heads
        self.enc_layers = enc_layers
        self.dec_layers = dec_layers
        self.d_ff = d_ff
        self.dropout = dropout

        # Room global context + boundary segment vector embeddings
        self.room_cat_emb = nn.Embedding(NUM_ROOM_CATS, d_model)
        self.room_global_proj = nn.Sequential(
            nn.Linear(ROOM_GLOBAL_DIM, d_model),
            nn.SiLU(),
            nn.Linear(d_model, d_model),
        )
        self.boundary_proj = nn.Sequential(
            nn.Linear(BOUNDARY_DIM, d_model),
            nn.SiLU(),
            nn.Linear(d_model, d_model),
            nn.LayerNorm(d_model),
        )

        enc_layer = nn.TransformerEncoderLayer(
            d_model=d_model,
            nhead=n_heads,
            dim_feedforward=d_ff,
            dropout=dropout,
            activation="gelu",
            batch_first=True,
            norm_first=True,
        )
        self.encoder = nn.TransformerEncoder(enc_layer, num_layers=enc_layers, enable_nested_tensor=False)
        self.enc_norm = nn.LayerNorm(d_model)

        # Autoregressive furniture decoder input embeddings
        self.cls_emb = nn.Embedding(VOCAB_SIZE, d_model)
        self.step_emb = nn.Embedding(MAX_FURN_ITEMS + 2, d_model)
        self.furn_cont_proj = nn.Sequential(
            nn.Linear(FURN_CONT_DIM, d_model),
            nn.SiLU(),
            nn.Linear(d_model, d_model),
        )
        self.dec_in_norm = nn.LayerNorm(d_model)

        dec_layer = nn.TransformerDecoderLayer(
            d_model=d_model,
            nhead=n_heads,
            dim_feedforward=d_ff,
            dropout=dropout,
            activation="gelu",
            batch_first=True,
            norm_first=True,
        )
        self.decoder = nn.TransformerDecoder(dec_layer, num_layers=dec_layers)
        self.dec_norm = nn.LayerNorm(d_model)

        # Factorized conditional output heads (class -> pos -> size -> orientation)
        self.cls_head = nn.Linear(d_model, OUT_CLS_SIZE)

        self.pos_cond = nn.Sequential(
            nn.Linear(d_model * 2, d_model),
            nn.GELU(),
            nn.LayerNorm(d_model),
        )
        self.pos_x_head = nn.Linear(d_model, POS_BINS)
        self.pos_y_head = nn.Linear(d_model, POS_BINS)

        self.pos_x_emb = nn.Embedding(POS_BINS, d_model // 2)
        self.pos_y_emb = nn.Embedding(POS_BINS, d_model // 2)

        self.size_cond = nn.Sequential(
            nn.Linear(d_model * 3, d_model),
            nn.GELU(),
            nn.LayerNorm(d_model),
        )
        self.size_w_head = nn.Linear(d_model, SIZE_BINS)
        self.size_d_head = nn.Linear(d_model, SIZE_BINS)

        self.size_w_emb = nn.Embedding(SIZE_BINS, d_model // 2)
        self.size_d_emb = nn.Embedding(SIZE_BINS, d_model // 2)

        self.ori_cond = nn.Sequential(
            nn.Linear(d_model * 4, d_model),
            nn.GELU(),
            nn.LayerNorm(d_model),
        )
        self.ori_head = nn.Linear(d_model, ORI_BINS)

    def config(self) -> dict:
        return {
            "d_model": self.d_model,
            "n_heads": self.n_heads,
            "enc_layers": self.enc_layers,
            "dec_layers": self.dec_layers,
            "d_ff": self.d_ff,
            "dropout": self.dropout,
        }

    def encode_room(
        self,
        room_cat: torch.Tensor,      # (B,) long
        room_global: torch.Tensor,   # (B, 8) float
        b_feats: torch.Tensor,       # (B, S_b, 12) float
        b_pad_mask: torch.Tensor,    # (B, S_b) bool, True = padded
    ) -> Tuple[torch.Tensor, torch.Tensor]:
        B = room_cat.shape[0]
        g_tok = (self.room_cat_emb(room_cat) + self.room_global_proj(room_global)).unsqueeze(1)  # (B, 1, D)
        b_tok = self.boundary_proj(b_feats)  # (B, S_b, D)
        src = torch.cat([g_tok, b_tok], dim=1)  # (B, 1+S_b, D)
        g_mask = torch.zeros((B, 1), dtype=torch.bool, device=b_pad_mask.device)
        src_pad_mask = torch.cat([g_mask, b_pad_mask], dim=1)
        mem = self.enc_norm(self.encoder(src, src_key_padding_mask=src_pad_mask))
        return mem, src_pad_mask

    def decode_hidden(
        self,
        mem: torch.Tensor,
        mem_pad_mask: torch.Tensor,
        in_cls: torch.Tensor,        # (B, T) long (starts with BOS_TOKEN)
        in_cont: torch.Tensor,       # (B, T, 6) float (zeros at BOS)
        tgt_pad_mask: Optional[torch.Tensor] = None,
    ) -> torch.Tensor:
        B, T = in_cls.shape
        pos_ids = torch.arange(T, device=in_cls.device).unsqueeze(0).expand(B, T)
        tok = self.cls_emb(in_cls) + self.furn_cont_proj(in_cont) + self.step_emb(pos_ids)
        tok = self.dec_in_norm(tok)
        causal_mask = torch.triu(torch.ones((T, T), dtype=torch.bool, device=in_cls.device), diagonal=1)
        h = self.decoder(
            tgt=tok,
            memory=mem,
            tgt_mask=causal_mask,
            tgt_key_padding_mask=tgt_pad_mask,
            memory_key_padding_mask=mem_pad_mask,
        )
        return self.dec_norm(h)

    def forward(
        self,
        room_cat: torch.Tensor,
        room_global: torch.Tensor,
        b_feats: torch.Tensor,
        b_pad_mask: torch.Tensor,
        in_cls: torch.Tensor,
        in_cont: torch.Tensor,
        tgt_cls: torch.Tensor,
        tgt_px: torch.Tensor,
        tgt_py: torch.Tensor,
        tgt_sw: torch.Tensor,
        tgt_sd: torch.Tensor,
        tgt_pad_mask: torch.Tensor,
    ) -> Dict[str, torch.Tensor]:
        mem, mem_pad = self.encode_room(room_cat, room_global, b_feats, b_pad_mask)
        h = self.decode_hidden(mem, mem_pad, in_cls, in_cont, tgt_pad_mask=tgt_pad_mask)

        cls_logits = self.cls_head(h)

        # Teacher-forced conditional chain for furniture steps (clamp END/pad to 0 safely; masked out in loss)
        safe_cls = tgt_cls.clamp(0, NUM_FURN_TYPES - 1)
        c_emb = self.cls_emb(safe_cls)

        h_pos = self.pos_cond(torch.cat([h, c_emb], dim=-1))
        px_logits = self.pos_x_head(h_pos)
        py_logits = self.pos_y_head(h_pos)

        p_emb = torch.cat([self.pos_x_emb(tgt_px.clamp(0, POS_BINS - 1)), self.pos_y_emb(tgt_py.clamp(0, POS_BINS - 1))], dim=-1)
        h_size = self.size_cond(torch.cat([h, c_emb, p_emb], dim=-1))
        sw_logits = self.size_w_head(h_size)
        sd_logits = self.size_d_head(h_size)

        s_emb = torch.cat([self.size_w_emb(tgt_sw.clamp(0, SIZE_BINS - 1)), self.size_d_emb(tgt_sd.clamp(0, SIZE_BINS - 1))], dim=-1)
        h_ori = self.ori_cond(torch.cat([h, c_emb, p_emb, s_emb], dim=-1))
        ori_logits = self.ori_head(h_ori)

        return {
            "cls": cls_logits,
            "px": px_logits,
            "py": py_logits,
            "sw": sw_logits,
            "sd": sd_logits,
            "ori": ori_logits,
        }

    @torch.no_grad()
    def generate(
        self,
        room_cat: int,
        room_global: torch.Tensor,       # (8,)
        b_feats: torch.Tensor,           # (S_b, 12)
        prefix_items: Optional[List[Tuple[int, float, float, float, float, float]]] = None,
        max_items: int = 12,
        temperature: float = 0.80,
        top_p: float = 0.88,
        min_items: int = 1,
        allowed_cls_ids: Optional[List[int]] = None,
        device: Optional[torch.device] = None,
    ) -> List[dict]:
        """Autoregressively sample a complete room furniture layout (optionally completing prefix_items).
        prefix_items: list of (cls_id, x_norm, y_norm, w_m, d_m, rot_rad) locked by user.
        """
        self.eval()
        dev = device or next(self.parameters()).device
        rc = torch.tensor([room_cat], dtype=torch.long, device=dev)
        rg = room_global.unsqueeze(0).to(dev)
        bf = b_feats.unsqueeze(0).to(dev)
        bm = torch.zeros((1, bf.shape[1]), dtype=torch.bool, device=dev)
        mem, mem_pad = self.encode_room(rc, rg, bf, bm)

        in_cls_list: List[int] = [BOS_TOKEN]
        in_cont_list: List[List[float]] = [[0.0] * FURN_CONT_DIM]
        generated: List[dict] = []

        if prefix_items:
            for c, xn, yn, wm, dm, rad in prefix_items[: max_items - 1]:
                in_cls_list.append(int(c))
                in_cont_list.append([float(xn), float(yn), float(wm), float(dm), math.sin(rad), math.cos(rad)])
                generated.append({
                    "cls": int(c),
                    "x_norm": float(xn),
                    "y_norm": float(yn),
                    "w_m": float(wm),
                    "d_m": float(dm),
                    "rot_rad": float(rad),
                    "locked": True,
                })

        allow_mask = None
        if allowed_cls_ids is not None:
            allow_mask = torch.full((OUT_CLS_SIZE,), float("-inf"), device=dev)
            for cid in allowed_cls_ids:
                allow_mask[cid] = 0.0
            allow_mask[END_TOKEN] = 0.0

        while len(generated) < max_items:
            in_cls = torch.tensor([in_cls_list], dtype=torch.long, device=dev)
            in_cont = torch.tensor([in_cont_list], dtype=torch.float32, device=dev)
            h_all = self.decode_hidden(mem, mem_pad, in_cls, in_cont)
            h_t = h_all[0, -1]  # (D,)

            c_logits = self.cls_head(h_t)
            if allow_mask is not None:
                c_logits = c_logits + allow_mask
            if len(generated) < min_items:
                c_logits = c_logits.clone()
                c_logits[END_TOKEN] = float("-inf")

            c_id = _sample_top_p(c_logits, temperature=temperature, top_p=top_p)
            if c_id == END_TOKEN:
                break

            c_emb = self.cls_emb(torch.tensor(c_id, dtype=torch.long, device=dev))
            h_pos = self.pos_cond(torch.cat([h_t, c_emb], dim=-1))
            bx = _sample_top_p(self.pos_x_head(h_pos), temperature=temperature * 0.85, top_p=top_p)
            by = _sample_top_p(self.pos_y_head(h_pos), temperature=temperature * 0.85, top_p=top_p)

            p_emb = torch.cat([
                self.pos_x_emb(torch.tensor(bx, dtype=torch.long, device=dev)),
                self.pos_y_emb(torch.tensor(by, dtype=torch.long, device=dev)),
            ], dim=-1)
            h_size = self.size_cond(torch.cat([h_t, c_emb, p_emb], dim=-1))
            bw = _sample_top_p(self.size_w_head(h_size), temperature=temperature * 0.70, top_p=0.80)
            bd = _sample_top_p(self.size_d_head(h_size), temperature=temperature * 0.70, top_p=0.80)

            s_emb = torch.cat([
                self.size_w_emb(torch.tensor(bw, dtype=torch.long, device=dev)),
                self.size_d_emb(torch.tensor(bd, dtype=torch.long, device=dev)),
            ], dim=-1)
            h_ori = self.ori_cond(torch.cat([h_t, c_emb, p_emb, s_emb], dim=-1))
            bo = _sample_top_p(self.ori_head(h_ori), temperature=temperature * 0.60, top_p=0.75)

            xn = dequantize_pos(bx)
            yn = dequantize_pos(by)
            wm = dequantize_size(bw)
            dm = dequantize_size(bd)
            rad = dequantize_angle(bo)

            in_cls_list.append(c_id)
            in_cont_list.append([xn, yn, wm, dm, math.sin(rad), math.cos(rad)])
            generated.append({
                "cls": c_id,
                "x_norm": xn,
                "y_norm": yn,
                "w_m": wm,
                "d_m": dm,
                "rot_rad": rad,
                "locked": False,
            })

        return generated

    @torch.inference_mode()
    def propose(self, rooms: List[dict], samples: int = 4, steps: int = 5, temperature: float = 0.75, top_p: float = 0.86) -> List[List[List[dict]]]:
        """Several samples for many rooms in one batch: room -> sample -> items (cls, x_norm, y_norm, rot_rad).

        A room is {'cat', 'global' (8,), 'bounds' (S, 12), 'allowed' [class ids], 'min_items', 'seed'}. Its random draws come
        from its own seed, so it gets the same answer whichever other rooms are asked about at the same time."""
        n, wide = len(rooms) * samples, max(len(r['bounds']) for r in rooms)
        bounds = torch.zeros((len(rooms), wide, BOUNDARY_DIM))
        pad = torch.ones((len(rooms), wide), dtype=torch.bool)
        allow = torch.full((len(rooms), OUT_CLS_SIZE), float('-inf'))
        draws = []
        for i, r in enumerate(rooms):
            k = len(r['bounds'])
            bounds[i, :k] = torch.as_tensor(r['bounds'])
            pad[i, :k] = False
            allow[i, list(r['allowed']) + [END_TOKEN]] = 0.0
            draws.append(torch.rand((samples, steps, 6), generator=torch.Generator().manual_seed(int(r['seed']))))
        mem, mem_pad = self.encode_room(torch.tensor([r['cat'] for r in rooms]), torch.stack([torch.as_tensor(r['global']) for r in rooms]), bounds, pad)
        many = lambda t: t.repeat_interleave(samples, dim=0)
        mem, mem_pad, allow, draw = many(mem), many(mem_pad), many(allow), torch.cat(draws)
        least = many(torch.tensor([r['min_items'] for r in rooms]))
        cls_in, cont_in = torch.full((n, 1), BOS_TOKEN), torch.zeros((n, 1, FURN_CONT_DIM))
        alive = torch.ones(n, dtype=torch.bool)
        out: List[List[dict]] = [[] for _ in range(n)]
        for step in range(steps):
            h = self.decode_hidden(mem, mem_pad, cls_in, cont_in)[:, -1]
            logits = self.cls_head(h) + allow
            logits[least > step, END_TOKEN] = float('-inf')
            cls = _pick(logits, temperature, top_p, draw[:, step, 0])
            alive &= cls != END_TOKEN
            if not bool(alive.any()):
                break
            safe = cls.clamp(max=NUM_FURN_TYPES - 1)
            c_emb = self.cls_emb(safe)
            h_pos = self.pos_cond(torch.cat([h, c_emb], dim=-1))
            bx = _pick(self.pos_x_head(h_pos), temperature * 0.85, top_p, draw[:, step, 1])
            by = _pick(self.pos_y_head(h_pos), temperature * 0.85, top_p, draw[:, step, 2])
            p_emb = torch.cat([self.pos_x_emb(bx), self.pos_y_emb(by)], dim=-1)
            h_size = self.size_cond(torch.cat([h, c_emb, p_emb], dim=-1))
            bw = _pick(self.size_w_head(h_size), temperature * 0.70, 0.80, draw[:, step, 3])
            bd = _pick(self.size_d_head(h_size), temperature * 0.70, 0.80, draw[:, step, 4])
            s_emb = torch.cat([self.size_w_emb(bw), self.size_d_emb(bd)], dim=-1)
            bo = _pick(self.ori_head(self.ori_cond(torch.cat([h, c_emb, p_emb, s_emb], dim=-1))), temperature * 0.60, 0.75, draw[:, step, 5])
            rows = []
            for i, (c, x, y, w, d, o) in enumerate(zip(safe.tolist(), bx.tolist(), by.tolist(), bw.tolist(), bd.tolist(), bo.tolist())):
                xn, yn, rad = dequantize_pos(x), dequantize_pos(y), dequantize_angle(o)
                rows.append([xn, yn, dequantize_size(w), dequantize_size(d), math.sin(rad), math.cos(rad)])
                if alive[i]:
                    out[i].append({'cls': c, 'x_norm': xn, 'y_norm': yn, 'rot_rad': rad})
            cls_in = torch.cat([cls_in, safe[:, None]], dim=1)
            cont_in = torch.cat([cont_in, torch.tensor(rows, dtype=torch.float32)[:, None]], dim=1)
        return [out[i * samples:(i + 1) * samples] for i in range(len(rooms))]
