package com.example.demo.nuscenes.repository;
import com.example.demo.nuscenes.domain.Dataset;
import java.util.List;
import java.util.Optional;
import org.springframework.data.repository.Repository;
import org.springframework.data.jpa.repository.Query;
public interface DatasetRepository extends Repository<Dataset, Long> {
 @Query(value="SELECT * FROM dataset WHERE id=:id AND deletion_requested_at IS NULL", nativeQuery=true)
 Optional<Dataset> findById(Long id);
 @Query(value="SELECT * FROM dataset WHERE deletion_requested_at IS NULL AND version NOT IN ('camvid-segnet','kitti-object-camera','a2d2-front','inferred-files') ORDER BY id", nativeQuery=true)
 List<Dataset> listAll();
}
