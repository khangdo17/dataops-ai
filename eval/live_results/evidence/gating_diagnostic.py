"""Read-only diagnostic: no provider calls, no writes, no config change. Counterfactual gating analysis."""
import json, sys, collections
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from dataops_ai.data_plane.repository import intelligence as repo
from dataops_ai.intelligence_plane.rag.retriever import retrieve
import os
URL=os.environ["DATABASE_URL"]  # read-only diagnostic; set it in your own shell
eng=create_engine(URL)
cases=json.load(open('../eval/final2/retrieval_cases.json'  # run from backend/))['cases']
with Session(eng) as s:
    s.execute(text("set transaction read only"))
    row=s.execute(text("select i.payload, i.result from eval_run_item i join eval_run r on r.id=i.run_id where r.name='live-eval-1' and i.phase='embed_queries'")).one()
    vec=dict(zip(row[0]['texts'],row[1]['vectors']))
    out=[]
    for c in cases:
        q=c['query']; v=vec[q]; rel=set(c['relevant'])
        lex=repo.query_lexemes(s,q); n,df=repo.term_document_frequencies(s,lex)
        inf=[w for w,k in df.items() if 0<k<=max(1,0.5*n)]
        def run(**kw):
            return retrieve(s,q,query_vector=v,embedding_model='text-embedding-3-small',mode='hybrid',top_k=5,include_synthetic=True,**kw)
        prod=run()
        nogate=run(min_informative_terms=0)
        nocut=run(vector_rel_cut=0.0)
        raw=run(min_informative_terms=0,vector_rel_cut=0.0,min_score=0.0)
        paths=lambda r:[i.source_path if i.kind!='synthetic' else i.source_path for i in r.items]
        top=[(i.source_path,round(i.scores.get('vector',0),3)) for i in raw.items][:3]
        out.append(dict(id=c['id'],sc=c['scenario'],informative=len(inf),prod_n=len(prod.items),prod_note=prod.note if hasattr(prod,'note') else '',nogate_n=len(nogate.items),nocut_n=len(nocut.items),top_vec=top[0][1] if top else None,top3=top,rel=sorted(rel)))
    json.dump(out,open('gating_diagnostic.json','w'),indent=1)
    s.rollback()
for o in out: print(o['id'],o['sc'][:10],'inf',o['informative'],'prod',o['prod_n'],'nogate',o['nogate_n'],'nocut',o['nocut_n'],'topvec',o['top_vec'])
