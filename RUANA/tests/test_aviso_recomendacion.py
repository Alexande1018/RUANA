import sqlite3
import threading

from core.services import difusion_soporte_service as m
from core.services.difusion_soporte_service import acciones_visibles


def test_aviso_recomendado_solo_llega_a_aliados_del_mismo_grupo():
    conn=sqlite3.connect(':memory:',factory=type('KeepConnection',(sqlite3.Connection,),{'close':lambda self:None}))
    conn.executescript('''
    CREATE TABLE aliados(id INTEGER PRIMARY KEY, codigo TEXT, grupo_id INT, estado TEXT, codigo_postal TEXT);
    CREATE TABLE ruana_soporte_conversaciones(id INTEGER PRIMARY KEY, aliado_codigo TEXT, asunto TEXT,categoria TEXT,estado TEXT,tipo TEXT,ultimo_mensaje_preview TEXT,tiene_no_leido_admin INT,tiene_no_leido_aliado INT,eliminada_por_admin INT,eliminada_por_aliado INT,ultimo_mensaje_en TEXT,actualizado_en TEXT);
    CREATE TABLE ruana_soporte_mensajes(id INTEGER PRIMARY KEY,conversacion_id INT, emisor_tipo TEXT,emisor_codigo TEXT,mensaje TEXT,leido_por_aliado INT,leido_por_admin INT);
    CREATE TABLE notificaciones_aliado(aliado_codigo TEXT,tipo TEXT,titulo TEXT,mensaje TEXT,metadata TEXT,leida INT);
    CREATE TABLE eventos_sistema(id INTEGER PRIMARY KEY,tipo TEXT,descripcion TEXT,actor_tipo TEXT,actor_codigo TEXT,metadata TEXT,creado_en TEXT DEFAULT CURRENT_TIMESTAMP);
    INSERT INTO aliados VALUES(1,'10001',8,'activo','03001'),(2,'10002',8,'activo','03110'),(3,'10003',9,'activo','46001'),(4,'10004',8,'activo','03005'),(5,'10005',8,'activo','45001'),(6,'10006',9,'activo','03001'),(7,'10007',8,'activo','03abc');
    INSERT INTO ruana_soporte_conversaciones(id,aliado_codigo,categoria,estado,tipo) VALUES(5,'10002','aviso','respondido','aviso');
    INSERT INTO ruana_soporte_mensajes(conversacion_id,emisor_tipo,mensaje) VALUES (5,'admin','Aviso previo');
    ALTER TABLE ruana_soporte_mensajes ADD COLUMN recomendacion_ficha_id BIGINT;
    ''')
    class DB:
        _lock=threading.Lock()
        backend='sqlite'
        def _connect(self):return conn
    db=DB()
    def send(codes,preview=False):
        return m.difundir(db,'test-admin',dict(texto='Aviso ficticio',codigos=codes,dry_run=preview,recomendacion_codigo='10001'))
    def rows():
        return conn.execute('SELECT COUNT(*) FROM ruana_soporte_mensajes').fetchone()[0]
    assert rows()==1
    assert send(['10002'],True)['destinatarios']==1 and rows()==1
    assert send(['10002','10003']).get('http')==400 and rows()==1
    assert send(['10005']).get('http')==400 and rows()==1
    assert send(['10006']).get('http')==400 and rows()==1
    assert send(['10007']).get('http')==400 and rows()==1
    r=send(['10002','10004'])
    assert r.get('status')=='success' and rows()==3
    c2=conn.execute("SELECT id FROM ruana_soporte_conversaciones WHERE aliado_codigo='10004'").fetchone()[0]
    assert list(acciones_visibles(conn.cursor(),5,'10002').values())==[{'tipo':'contactar_aliado','ficha_id':1}]
    assert list(acciones_visibles(conn.cursor(),c2,'10004').values())==[{'tipo':'contactar_aliado','ficha_id':1}]
    assert acciones_visibles(conn.cursor(),5,'10004')=={}
    assert acciones_visibles(conn.cursor(),5,'10003')=={}
    assert send(['10002']).get('http')==429 and rows()==3
    conn.execute("UPDATE aliados SET codigo_postal='03abc' WHERE codigo='10002'")
    assert acciones_visibles(conn.cursor(),5,'10002')=={}
    conn.execute("UPDATE aliados SET codigo_postal='03110' WHERE codigo='10002'")
    conn.execute("UPDATE aliados SET grupo_id=9 WHERE codigo='10002'")
    assert acciones_visibles(conn.cursor(),5,'10002')=={}
    assert len(acciones_visibles(conn.cursor(),c2,'10004'))==1
    conn.execute("UPDATE aliados SET estado='suspendido' WHERE codigo='10001'")
    assert acciones_visibles(conn.cursor(),c2,'10004')=={}
    conn.execute("UPDATE aliados SET estado='activo' WHERE codigo='10001'")
    conn.execute("UPDATE ruana_soporte_conversaciones SET eliminada_por_aliado=1 WHERE id=?",(c2,))
    assert acciones_visibles(conn.cursor(),c2,'10004')=={}
    assert rows()==3
