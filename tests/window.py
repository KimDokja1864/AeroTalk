"""Native smoke test for the Windows workflow. No account or network."""
from pathlib import Path
import base64
import io
import sys
import tempfile
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import client
root=client.tk.Tk()
errors=[]
root.report_callback_exception=lambda t,v,tb:errors.append(str(v))
app=client.Desktop(root)
root.update()
app.layout()
root.update()
assert len(app.visible)==1 and app.visible[0]['name']=='ChatGPT'
assert app.body.targets and app.thumbs
item=app.rows[-1]
assert item['image']
app.open_photo(item)
root.update()
assert app.viewers[-1].winfo_exists()
app.viewers[-1].destroy()
app.entry.insert('1.0','Тест')
app.submit()
assert app.rows[-1]['text']=='Тест'
with tempfile.TemporaryDirectory() as d:
    name=Path(d)/'фото.jpg'
    client.decode(client.DUSK).convert('RGB').save(name,format='JPEG')
    with patch.object(client.filedialog,'askopenfilename',return_value=str(name)):
        app.upload(True)
    assert app.rows[-1]['file']==name.name
    target=Path(d)/'copy.jpg'
    with patch.object(client.filedialog,'asksaveasfilename',return_value=str(target)):
        app.download(app.rows[-1])
    assert target.read_bytes()==name.read_bytes()
    if sys.platform=='win32':
        native=client.windows_local_png(name)
        assert client.decode(native).size==(1200,720)
    with patch.object(client,'Image',None):
        app.reset(True)
        root.update()
        app.open_photo(app.rows[-1])
        root.update()
        assert app.viewers[-1].winfo_exists()
        app.viewers[-1].destroy()
app.search.insert(0,'sleepyhead')
app.filter(True)
root.update()
assert any(isinstance(w,client.tk.Toplevel) for w in root.winfo_children())
root.after(180,app.quit)
root.mainloop()
assert not errors,errors
