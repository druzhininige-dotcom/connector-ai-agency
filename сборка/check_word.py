
import os, win32com.client as w
src = r"C:\Users\druzh\OneDrive\Desktop\отчеты Гермес\Прочее\2026-12-29\[ЗАДАЧА-CONNECTOR]_рынок_РФ_и_зарубеж_что_добавить_в_оффер_2026-12-29.docx"
dst = os.path.join(os.path.dirname(src), "проверка_вида.pdf")
app = w.Dispatch("Word.Application")
app.Visible = False
doc = app.Documents.Open(src, ReadOnly=True)
doc.ExportAsFixedFormat(dst, 17)
print("pages", doc.ComputeStatistics(2))
print("tables", doc.Tables.Count)
doc.Close(False); app.Quit()
print("PDF", dst, os.path.getsize(dst))
