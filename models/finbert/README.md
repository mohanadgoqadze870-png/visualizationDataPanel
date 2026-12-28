# 本地英文金融情绪模型

P2 使用 [Xenova/finbert](https://huggingface.co/Xenova/finbert) 的 onnx/model_quantized.onnx、tokenizer.json、config.json。原始模型为 [ProsusAI/finbert](https://huggingface.co/ProsusAI/finbert)，按原模型 [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/) 条件供个人非商业研究使用。ONNX 文件在本地重命名为 model.onnx，未改动权重。标签顺序为 positive、negative、neutral。
