#!/usr/bin/env python3
"""Check the whole catalogue and every collected public approval-news cache."""
import argparse
import json
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'pipeline')]
import development_news_audit as audit
import real_estate_search as search
from evaluate_reconstruction_ai import catalogue
import news_catalysts

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--news-dir',type=Path,default=news_catalysts.CACHE_DIR)
    args=parser.parse_args()
    entities,excluded=catalogue(search)
    report=audit.audit(entities,args.news_dir);report['excluded']=excluded
    args.output.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps(report['counts'],ensure_ascii=False))
    raise SystemExit(bool(report['findings'] or report['errors']))
