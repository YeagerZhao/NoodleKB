# Attention 阅读卡

## 缩放点积
Scaled dot-product attention 使用 query 与 key 的点积计算关联，除以键维度平方根后进行 softmax，再对 value 加权。

## 因果掩码
因果掩码限制当前位置访问未来 token，保证自回归生成只能使用此前位置。

## KV Cache
KV Cache 缓存已有 token 的 key 和 value，避免逐步生成时重复计算这些投影。
