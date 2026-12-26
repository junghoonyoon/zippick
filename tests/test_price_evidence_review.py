import datetime
import unittest
from unittest.mock import patch

import price_valuation as pv
from price_evidence_review import review_trade, extra_floor_history


class EvidenceTest(unittest.TestCase):
    def test_exclude_rounded_half_steps(self):
        for price in (0.895, 0.985):
            row = dict(latestDealDate='2026-10-24', latestDealPriceEok=round(price,2),
                       latestDealFloor='6', latestDealExclusiveArea=14.677)
            pool = [dict(dealDate=d, floor=f, exclusiveArea=14.677, dealAmountEok=p)
                    for d,f,p in [('2026-10-24','6',price),('2026-06-04','5',.92),
                                  ('2026-05-13','2',.85),('2026-05-12','6',1.05)]]
            with patch.object(pv,'_cached_history',return_value=(pool,'cached')):
                result, _ = pv._comparison_inputs(row, datetime.date(2026,12,25))
            self.assertEqual(len(result['valuationTrades']),3)
            self.assertEqual(pv._floor_comparison(result)[0]['status'],'matched')
            self.assertEqual(pv._floor_comparison(result)[0]['lowFloorCount'],1)

    def test_screen(self):
        past=[['2026-10-01',59,10000,'5','중개거래']]*3
        idx=[['2026-10-01',100],['2026-11-01',100]]
        for m,flag in [(7000,'우선 추천 보류'),(12000,'특이 거래'),(9000,'가격 차이'),(10001,'10% 미만')]:
            target=['2026-11-01',59,m,'6','중개거래']
            self.assertEqual(review_trade(target,past,idx)['flag'],flag)
        target=['2026-11-01',59,7000,'6','중개거래']
        idx[-1][-1]=70
        self.assertFalse(review_trade(target,past,idx)['hold'])
        mixed=past[:2]+[target,['2026-10-01',84,30000,'5','중개거래'],['2026-10-10',59,30000,'5','직거래']]
        self.assertIsNone(review_trade(target,mixed,idx)['gap'])
        self.assertIsNone(review_trade(target,past,[])['adjusted_gap'])

    def test_supplement_needs_recent_anchor_and_index(self):
        past=[['2026-01-01',59,10000,'5','중개거래']]*3
        target=['2026-12-02',59,9000,'6','중개거래']
        idx=[['2026-01-01',100],['2026-11-01',100],['2026-12-21',110]]
        def extra():return extra_floor_history(target,past,idx,'2026-12-25',6)
        self.assertIsNone(extra())
        past.append(['2026-11-01',59,10000,'5','중개거래'])
        self.assertEqual(extra(),(12,4,11000))
        idx.pop(0)
        self.assertIsNone(extra())
