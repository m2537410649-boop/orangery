"""ClementineNet — Lightweight Edge-Conditioned Room-GNN (~0.28M params, ~1.1 MB).

Pure PyTorch (zero PyG dependency), optimized for Apple Silicon MPS & CPU (< 3 ms per apartment).
"""

from __future__ import annotations

import math
from typing import Tuple

import torch
import torch.nn as nn
import torch.nn.functional as F

from clementine.taxonomy import EDGE_FEAT_DIM, NODE_FEAT_DIM, NUM_CLASSES


def _scatter_softmax(scores: torch.Tensor, index: torch.Tensor, num_nodes: int) -> torch.Tensor:
    """Numerically stable segment softmax over dst nodes (pure PyTorch, MPS-safe)."""
    # scores: (E, H), index: (E,)
    E, H = scores.shape
    if E == 0:
        return scores
    # Compute per-node max using scatter_reduce (amax)
    max_per_node = torch.full((num_nodes, H), -1e9, device=scores.device, dtype=scores.dtype)
    idx_exp = index.unsqueeze(-1).expand(-1, H)
    max_per_node.scatter_reduce_(0, idx_exp, scores, reduce="amax", include_self=True)
    exp_s = torch.exp((scores - max_per_node[index]).clamp(-20.0, 20.0))
    sum_per_node = torch.zeros((num_nodes, H), device=scores.device, dtype=scores.dtype)
    sum_per_node.index_add_(0, index, exp_s)
    return exp_s / (sum_per_node[index] + 1e-8)


class RoomGATBlock(nn.Module):
    """Edge-conditioned multi-head GATv2 block with apartment-level global context fusion."""

    def __init__(self, d_model: int, n_heads: int = 4, dropout: float = 0.15):
        super().__init__()
        assert d_model % n_heads == 0
        self.d_model = d_model
        self.n_heads = n_heads
        self.d_head = d_model // n_heads

        self.norm1 = nn.LayerNorm(d_model)
        self.w_src = nn.Linear(d_model, d_model, bias=False)
        self.w_dst = nn.Linear(d_model, d_model, bias=False)
        self.w_edge = nn.Linear(d_model, d_model, bias=False)
        self.w_val = nn.Linear(d_model, d_model, bias=False)
        self.attn_vec = nn.Parameter(torch.empty(n_heads, self.d_head))
        nn.init.xavier_uniform_(self.attn_vec)

        self.out_proj = nn.Linear(d_model, d_model)
        self.global_proj = nn.Linear(d_model * 2, d_model)
        self.drop = nn.Dropout(dropout)

        self.norm2 = nn.LayerNorm(d_model)
        self.ffn = nn.Sequential(
            nn.Linear(d_model, d_model * 2),
            nn.GELU(),
            nn.Dropout(dropout),
            nn.Linear(d_model * 2, d_model),
            nn.Dropout(dropout),
        )

    def forward(
        self,
        h: torch.Tensor,
        edge_index: torch.Tensor,
        e_emb: torch.Tensor,
        batch: torch.Tensor,
        num_graphs: int,
    ) -> torch.Tensor:
        N, D = h.shape
        H, Dh = self.n_heads, self.d_head
        h_norm = self.norm1(h)

        # 1. Edge-conditioned multi-head attention message passing
        if edge_index.numel() > 0:
            src, dst = edge_index[0], edge_index[1]
            q_dst = self.w_dst(h_norm)[dst].view(-1, H, Dh)
            k_src = self.w_src(h_norm)[src].view(-1, H, Dh)
            k_e = self.w_edge(e_emb).view(-1, H, Dh)

            # GATv2 dynamic attention
            att_in = F.leaky_relu(q_dst + k_src + k_e, 0.2)
            scores = (att_in * self.attn_vec.unsqueeze(0)).sum(dim=-1) / math.sqrt(Dh)
            alpha = _scatter_softmax(scores, dst, N)
            alpha = self.drop(alpha)

            v_msg = (self.w_val(h_norm)[src].view(-1, H, Dh) + k_e) * alpha.unsqueeze(-1)
            agg = torch.zeros((N, H, Dh), device=h.device, dtype=h.dtype)
            agg.index_add_(0, dst, v_msg)
            msg = self.out_proj(agg.view(N, D))
        else:
            msg = torch.zeros_like(h)

        # 2. Whole-apartment global context (mean + max pooling over each graph)
        g_sum = torch.zeros((num_graphs, D), device=h.device, dtype=h.dtype)
        g_cnt = torch.zeros((num_graphs, 1), device=h.device, dtype=h.dtype)
        g_sum.index_add_(0, batch, h_norm)
        g_cnt.index_add_(0, batch, torch.ones((N, 1), device=h.device, dtype=h.dtype))
        g_mean = g_sum / g_cnt.clamp(min=1.0)

        g_max = torch.full((num_graphs, D), -1e9, device=h.device, dtype=h.dtype)
        g_max.scatter_reduce_(0, batch.unsqueeze(-1).expand(-1, D), h_norm, reduce="amax", include_self=True)
        g_ctx = self.global_proj(torch.cat([g_mean[batch], g_max[batch]], dim=-1))

        h = h + self.drop(msg + 0.5 * g_ctx)
        h = h + self.ffn(self.norm2(h))
        return h


class ClementineNet(nn.Module):
    """2nd Citrus Model: Room-level Semantic Graph Neural Network."""

    def __init__(
        self,
        node_dim: int = NODE_FEAT_DIM,
        edge_dim: int = EDGE_FEAT_DIM,
        d_model: int = 96,
        n_layers: int = 5,
        n_heads: int = 4,
        num_classes: int = NUM_CLASSES,
        dropout: float = 0.15,
    ):
        super().__init__()
        self.node_dim = node_dim
        self.edge_dim = edge_dim
        self.d_model = d_model
        self.n_layers = n_layers
        self.n_heads = n_heads
        self.num_classes = num_classes

        self.node_enc = nn.Sequential(
            nn.Linear(node_dim, d_model),
            nn.LayerNorm(d_model),
            nn.GELU(),
            nn.Linear(d_model, d_model),
        )
        self.edge_enc = nn.Sequential(
            nn.Linear(edge_dim, d_model),
            nn.LayerNorm(d_model),
            nn.GELU(),
            nn.Linear(d_model, d_model),
        )
        self.blocks = nn.ModuleList(
            [RoomGATBlock(d_model=d_model, n_heads=n_heads, dropout=dropout) for _ in range(n_layers)]
        )
        self.head_norm = nn.LayerNorm(d_model)
        self.head = nn.Sequential(
            nn.Linear(d_model, d_model),
            nn.GELU(),
            nn.Dropout(dropout),
            nn.Linear(d_model, num_classes),
        )

    def forward(
        self,
        x: torch.Tensor,
        edge_index: torch.Tensor,
        edge_attr: torch.Tensor,
        batch: torch.Tensor,
        num_graphs: int,
    ) -> torch.Tensor:
        h = self.node_enc(x)
        e = self.edge_enc(edge_attr) if edge_attr.numel() > 0 else edge_attr.new_zeros((0, self.d_model))
        for blk in self.blocks:
            h = blk(h, edge_index, e, batch, num_graphs)
        return self.head(self.head_norm(h))

    def config(self) -> dict:
        return {
            "node_dim": self.node_dim,
            "edge_dim": self.edge_dim,
            "d_model": self.d_model,
            "n_layers": self.n_layers,
            "n_heads": self.n_heads,
            "num_classes": self.num_classes,
        }
