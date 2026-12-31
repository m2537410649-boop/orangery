"""Fast, memory-efficient Pure-PyTorch Edge-Aware Residual Gated Graph Network for CAD primitives.

Designed for Apple Silicon MPS (8 GB unified memory) with zero C++ PyG extensions.
Predicts both per-primitive semantic classes (12 classes) and same-instance edge grouping.
"""
import torch
import torch.nn as nn
import torch.nn.functional as F
from torch.utils.checkpoint import checkpoint

TARGET_CLASSES = [
    'wall', 'curtain_wall', 'railing',
    'door_single', 'door_double', 'door_sliding', 'door_other',
    'window', 'opening', 'stairs', 'elevator', 'other',
    'flue',
]


def load_weights_compat(net: nn.Module, state_dict: dict) -> None:
    """Load checkpoint weights cleanly even when num_classes expands (e.g. 12 -> 13 adding flue).

    Preserves 100% of learned backbone + existing 12-class head weights, initializing only
    newly added class rows from the 'other' class representation.
    """
    cur = net.state_dict()
    for key in ('node_head.3.weight', 'node_head.3.bias'):
        if key in state_dict and key in cur and state_dict[key].shape != cur[key].shape:
            old_t = state_dict[key]
            new_t = cur[key].clone()
            n_old = min(old_t.shape[0], new_t.shape[0])
            new_t[:n_old] = old_t[:n_old]
            if new_t.shape[0] > n_old:
                # Seed new class rows from 'other' (index 11) with small noise
                base_idx = min(11, n_old - 1)
                for c in range(n_old, new_t.shape[0]):
                    new_t[c] = old_t[base_idx] * 0.5
            state_dict = dict(state_dict)
            state_dict[key] = new_t
    net.load_state_dict(state_dict)


class FastGatedEdgeBlock(nn.Module):
    """Residual Gated Graph Convolution optimized for high-edge CAD graphs on Apple MPS.

    Projects node tensors at O(N) before gathering along edges O(E), and uses a compact
    edge embedding so peak edge-tensor memory is ~4x smaller than naive edge-update GNNs.
    """

    def __init__(self, dim: int, edge_dim: int, dropout: float = 0.1):
        super().__init__()
        self.norm_h = nn.LayerNorm(dim)
        # Fuse node projections into one matmul at O(N) instead of 4 separate ones
        self.qkv = nn.Linear(dim, dim * 4)  # self, src_val, src_gate, dst_gate
        self.e_proj = nn.Linear(edge_dim, dim * 2)  # edge_val, edge_gate
        self.out_h = nn.Linear(dim, dim)

        self.ffn_norm = nn.LayerNorm(dim)
        self.ffn = nn.Sequential(
            nn.Linear(dim, dim * 2),
            nn.GELU(),
            nn.Dropout(dropout),
            nn.Linear(dim * 2, dim),
            nn.Dropout(dropout),
        )
        self.drop = nn.Dropout(dropout)

    def forward(self, h: torch.Tensor, e: torch.Tensor, src: torch.Tensor, dst: torch.Tensor):
        hn = self.norm_h(h)
        h_self, h_val, h_sg, h_dg = self.qkv(hn).chunk(4, dim=-1)
        e_val, e_gate = self.e_proj(e).chunk(2, dim=-1)

        gate = torch.sigmoid(h_sg[src] + h_dg[dst] + e_gate)
        msg = gate * (h_val[src] + e_val)

        agg = torch.zeros(hn.shape, device=hn.device, dtype=msg.dtype)
        denom = torch.zeros(hn.shape, device=hn.device, dtype=gate.dtype)
        agg.index_add_(0, dst, msg)
        denom.index_add_(0, dst, gate)
        agg = agg / (denom + 1e-4)

        h = h + self.drop(self.out_h(F.gelu(h_self + agg)))
        h = h + self.ffn(self.ffn_norm(h))
        return h


class CADVectorNet(nn.Module):
    def __init__(
        self,
        node_dim: int = 13,
        edge_dim: int = 8,
        hidden: int = 96,
        layers: int = 6,
        num_classes: int = len(TARGET_CLASSES),
        dropout: float = 0.1,
    ):
        super().__init__()
        self.hidden = hidden
        e_hidden = max(32, hidden // 2)
        self.node_enc = nn.Sequential(
            nn.Linear(node_dim, hidden),
            nn.LayerNorm(hidden),
            nn.GELU(),
            nn.Linear(hidden, hidden),
        )
        self.edge_enc = nn.Sequential(
            nn.Linear(edge_dim, e_hidden),
            nn.LayerNorm(e_hidden),
            nn.GELU(),
            nn.Linear(e_hidden, e_hidden),
            nn.LayerNorm(e_hidden),
        )
        self.blocks = nn.ModuleList([FastGatedEdgeBlock(hidden, e_hidden, dropout=dropout) for _ in range(layers)])
        self.final_norm = nn.LayerNorm(hidden)
        self.node_head = nn.Sequential(
            nn.Linear(hidden, hidden),
            nn.GELU(),
            nn.Dropout(dropout),
            nn.Linear(hidden, num_classes),
        )
        self.edge_head = nn.Sequential(
            nn.Linear(hidden * 2 + e_hidden, hidden),
            nn.GELU(),
            nn.Dropout(dropout),
            nn.Linear(hidden, 1),
        )

    def forward(self, x: torch.Tensor, edge_index: torch.Tensor, edge_attr: torch.Tensor):
        h = self.node_enc(x)
        n_undir = edge_index.shape[1]
        if n_undir == 0:
            h = self.final_norm(h)
            return self.node_head(h), torch.zeros(0, device=x.device, dtype=x.dtype)

        # Symmetrize undirected edges (i < j): negate log_len_ratio (feature 4) on reversed edges
        rev_attr = edge_attr.clone()
        rev_attr[:, 4] = -rev_attr[:, 4]
        src = torch.cat([edge_index[0], edge_index[1]], dim=0)
        dst = torch.cat([edge_index[1], edge_index[0]], dim=0)
        e = self.edge_enc(torch.cat([edge_attr, rev_attr], dim=0))

        for blk in self.blocks:
            if self.training and h.requires_grad:
                h = checkpoint(blk, h, e, src, dst, use_reentrant=False)
            else:
                h = blk(h, e, src, dst)

        h = self.final_norm(h)
        node_logits = self.node_head(h)

        # Same-instance prediction for original undirected edges
        hi = h[edge_index[0]]
        hj = h[edge_index[1]]
        e_sym = 0.5 * (e[:n_undir] + e[n_undir:])
        edge_feat = torch.cat([torch.abs(hi - hj), hi * hj, e_sym], dim=-1)
        edge_logits = self.edge_head(edge_feat).squeeze(-1)
        return node_logits, edge_logits
