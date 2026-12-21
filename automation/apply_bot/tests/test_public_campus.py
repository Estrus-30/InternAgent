"""公开官网解析和停止条件，全程不联网。"""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from apply_bot import campus, public_campus as pc


def ms_page(start, end, total, keys):
    filters = '<input id="tax-234821" checked><input id="tax-243738" checked>'
    cards = ''.join(f'<article class="card card--job-opportunity"><a href="{pc.MS_JOB}{key}/">'
                    '<span>Data Science Intern</span></a><div class="card__locations">'
                    '<span>Location</span>: Shanghai, China</div></article>' for key in keys)
    return f'{filters} Showing {start} - {end} of {total} results {cards}'


class PublicCampusTests(unittest.TestCase):
    def test_baidu_only_intern_list(self):
        key = "12345678-abcd-abcd-abcd-012345678901"
        row = dict(postId=key, name="产品实习生", workPlace="上海市", projectType="日常实习项目",
                   workContent="工作:undefined, 保留原文", serviceCondition="每周三天")
        listing = dict(pageNum=1, total=300, recruitType="INTERN",
                       listDetailData=[row, dict(row, projectType="校招"), dict(row, postId="../x")])
        text = 'window.__INITIAL_DATA__ ={"unused":undefined,"listData":' + json.dumps(listing) + '}; window.prefix="/jobs"'
        result = pc.baidu_jobs(text, "百度")
        self.assertEqual(len(result["results"]), 1)
        self.assertIn(":undefined,", result["results"][0]["description"])
        self.assertTrue(result["results"][0]["url"].endswith("/INTERN/" + key))
        self.assertFalse(result["meta"]["complete"])
        with self.assertRaises(RuntimeError):
            pc.baidu_jobs(text.replace("INTERN", "SOCIAL"), "百度")

    def test_baidu_keyword_must_be_confirmed(self):
        board = campus.BOARDS["baidu"]
        term = "数据分析 & AI"
        def page(keyword):
            listing = dict(keyWord=keyword, pageNum=1, total=0, recruitType="INTERN", listDetailData=[])
            return 'window.__INITIAL_DATA__ =' + json.dumps(dict(listData=listing)) + '; window.prefix="/jobs"'
        read = Mock(return_value=page(term))
        self.assertTrue(pc.baidu_search(board, term, read)["meta"]["complete"])
        self.assertIn("&search=%E6%95%B0%E6%8D%AE%E5%88%86%E6%9E%90+%26+AI", read.call_args.args[0])
        with self.assertRaises(RuntimeError):
            pc.baidu_search(board, term, lambda url: page(""))
        read = Mock(return_value=page(""))
        pc.baidu_search(board, "实习", read)
        read.assert_called_once_with(board["url"])

    def test_index_only_accepts_official_intern_details(self):
        def link(path, title="Data Analyst Intern"):
            return dict(url="https://" + path, city="Shanghai", title=title)
        apple = "jobs.apple.com/en-us/details/123-456/data-analyst"
        pdd = "careers.pddglobalhr.com/campus/intern/detail?positionId=12345678-abcd-abcd-abcd-012345678901"
        results = campus.indexed_links([
            link(apple + "?utm=tag"), link(apple), link(apple.replace(".com", ".com.example.org")),
            link(pdd + "&ref=tag"), link(pdd.replace("intern", "grad")),
            link("www.tesla.com/careers/search/job/123", "Internal Auditor"),
            link("www.tesla.com/careers/search/job/456", "Internship, Finance")])
        self.assertEqual(len(results), 3)
        self.assertEqual(results[0]["url"], "https://" + apple)
        self.assertEqual(results[1]["url"], "https://" + pdd)
        queries = {x["company"]: x["query"] for x in campus.index_queries(["数据分析"], ["上海"])}
        self.assertIn('"Data Analyst"', queries["apple"])
        self.assertIn('"上海"', queries["pdd"])

    def test_research_last_page_and_repeat(self):
        first = ms_page(1, 2, 3, ["a", "b"])
        read = Mock(side_effect=[first, ms_page(3, 4, 3, ["c"])])
        result = pc.research_jobs(campus.BOARDS["microsoft"], "Shanghai", read)
        self.assertEqual([j["id"] for j in result["results"]], ["a", "b", "c"])
        self.assertFalse(result["meta"]["stopped"])
        for bad in (first, RuntimeError("HTTP 429")):
            read = Mock(side_effect=[first, bad])
            result = pc.research_jobs(campus.BOARDS["microsoft"], "Shanghai", read)
            self.assertTrue(result["meta"]["stopped"])
            self.assertEqual(len(result["results"]), 2)
            self.assertEqual(read.call_count, 2)

    def test_research_city_and_origin(self):
        read = Mock()
        result = pc.research_jobs(campus.BOARDS["microsoft"], "Shenzhen", read)
        self.assertFalse(result["meta"]["complete"])
        with self.assertRaises(RuntimeError):
            pc.research_detail("abc", "https://example.org/abc/", read)
        read.assert_not_called()
        page = ms_page(1, 1, 1, ["a"]).replace(pc.MS_JOB, "https://example.com/")
        self.assertEqual(pc.research_list(page, "Shanghai", "微软", 1)[0], [])
        with self.assertRaises(RuntimeError):
            pc.research_list(page, "Beijing", "微软", 1)

    def test_huawei_type_and_page(self):
        response = Mock(status=200)
        response.request.post_data_json = dict(jobType="CR", recruitmentType=["INTERN"], curPage=1)
        row = dict(advertisementId=123, jobName="开发", scenarioName="实习生", workPlace="上海")
        response.json.return_value = dict(status="SUCCESS", data=dict(
            pageVO=dict(curPage=1, totalRows=2), result=[row, dict(row, scenarioName="应届生")]))
        jobs, size, total = campus.huawei_rows(response, 1)
        self.assertEqual((len(jobs), size, total), (1, 2, 2))
        self.assertTrue(jobs[0]["url"].endswith("advertisementId=123"))
        with self.assertRaises(RuntimeError):
            campus.huawei_rows(response, 2)
        response.request.post_data_json["recruitmentType"] = ["GRADUATE"]
        with self.assertRaises(RuntimeError):
            campus.huawei_rows(response, 1)

    def test_huawei_directions_bound_to_parent(self):
        def response(query, data):
            r = Mock(status=200)
            r.request.post_data_json = query
            r.json.return_value = dict(status="SUCCESS", data=data)
            return r
        info = dict(advertisementId=123, jobId=999, scenarioName="实习生", mainBusiness="请您详见岗位意向中的岗位职责",
                    jobRequire="请您详见岗位意向中的岗位要求")
        row = dict(jobId=999, positionIntention="行业分析", fullJobPlaceList=[dict(jobPlaceName="上海")],
                   jobResponsibilities="一<br>二", jobDemand="沟通")
        details = {"getRecruitmentPositionDetail": response(dict(advertisementId="123"), info)}
        with self.assertRaises(RuntimeError):
            campus.huawei_detail("123", details)
        rows = [row, dict(row, positionIntention="算法", fullJobPlaceList=[dict(jobPlaceName="北京")])]
        details["getPositionIntentionList"] = response(dict(jobId=999), rows)
        desc = campus.huawei_detail("123", details)["description"]
        self.assertIn("【行业分析】上海\n岗位职责\n一 二", desc)
        self.assertIn("【算法】北京", desc)
        self.assertNotIn("详见岗位意向", desc)
        with self.assertRaises(RuntimeError):
            campus.huawei_detail("124", details)
        row["jobId"] = 888
        with self.assertRaises(RuntimeError):
            campus.huawei_detail("123", details)
        with self.assertRaises(RuntimeError):
            campus.request("no-bun", "detail", "huawei", "123", "https://example.org/123")

    def test_denied_rules_stop_before_get(self):
        with patch.object(pc, "build_opener") as opener:
            with self.assertRaises(RuntimeError):
                pc.public_html("https://example.com", Mock(side_effect=RuntimeError("robots.txt")))
            opener.assert_not_called()


if __name__ == "__main__":
    unittest.main()
