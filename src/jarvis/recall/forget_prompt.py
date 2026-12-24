"""Confirmation for the existing local knowledge-delete command."""


def confirm_knowledge_forget(memory, fields, *, input_stream, output):
    if fields.keys() != {"key", "expected_version", "conversation_id"}:
        raise ValueError("invalid knowledge forget fields")
    plan = memory.preview_knowledge_forget(**fields)
    if plan is None:
        print("JARVIS: Kayıt bulunamadı veya sürümü değişti. Hiçbir şey silinmedi.", file=output)
        return 1
    print("JARVIS: Seçili kayıt ve aşağıdaki sohbet mesajları silinecek:", file=output)
    for cid, count in plan.conversations:
        print(f"- {cid}: {count} mesaj", file=output)
    print("Başka sohbetlerdeki kopyalar kalabilir. Onaylıyor musun? (evet/hayır)",
          file=output, flush=True)
    if input_stream.readline().strip().casefold() != "evet":
        print("JARVIS: Vazgeçildi. Hiçbir şey silinmedi.", file=output)
        return 1
    if not memory.apply_knowledge_forget(plan):
        print("JARVIS: Kapsam değişti veya korunacak bir kayıt bağlı. Hiçbir şey silinmedi.", file=output)
        return 1
    print("JARVIS: Seçili kayıt ve onaylanan sohbet mesajları silindi. "
          "Başka sohbetlerdeki kopyalar kalabilir.", file=output)
    return 0
